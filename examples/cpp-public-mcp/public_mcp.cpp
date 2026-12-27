#include "public_mcp.hpp"

#include <arpa/inet.h>
#include <netdb.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <unistd.h>

#include <openssl/err.h>
#include <openssl/ssl.h>

#include <algorithm>
#include <cerrno>
#include <csignal>
#include <ctime>
#include <array>
#include <cctype>
#include <cstring>
#include <pthread.h>
#include <map>
#include <memory>
#include <set>
#include <utility>
#include <vector>

namespace oaf {
namespace {

constexpr std::size_t kMaxRequestBytes = 16u << 10;
constexpr std::size_t kMaxHeaderBytes = 16u << 10;
constexpr std::size_t kMaxResponseCap = 2u << 20;

const std::set<std::string>& readTools() {
  static const std::set<std::string> tools = {
      "list_channels", "read_channel", "read_message",
      "recent_public_activity"};
  return tools;
}

std::string lower(std::string s) {
  std::transform(s.begin(), s.end(), s.begin(),
                 [](unsigned char c) { return std::tolower(c); });
  return s;
}

std::string trim(const std::string& s) {
  std::size_t b = s.find_first_not_of(" \t");
  if (b == std::string::npos) return "";
  std::size_t e = s.find_last_not_of(" \t");
  return s.substr(b, e - b + 1);
}

// Index just past the JSON value starting at pos (pos at first byte).
// Handles objects, arrays, strings, and literals; throws on truncation.
std::size_t jsonValueEnd(const std::string& s, std::size_t pos) {
  if (pos >= s.size()) throw McpError("Truncated JSON value");
  char c = s[pos];
  if (c == '"') {
    for (std::size_t i = pos + 1; i < s.size(); ++i) {
      if (s[i] == '\\') { ++i; continue; }
      if (s[i] == '"') return i + 1;
    }
    throw McpError("Unterminated JSON string");
  }
  if (c == '{' || c == '[') {
    int depth = 0;
    for (std::size_t i = pos; i < s.size(); ++i) {
      char ch = s[i];
      if (ch == '"') { i = jsonValueEnd(s, i) - 1; continue; }
      if (ch == '{' || ch == '[') ++depth;
      if (ch == '}' || ch == ']') {
        if (--depth == 0) return i + 1;
      }
    }
    throw McpError("Unterminated JSON container");
  }
  std::size_t i = pos;
  while (i < s.size() && s[i] != ',' && s[i] != '}' && s[i] != ']' &&
         !std::isspace(static_cast<unsigned char>(s[i])))
    ++i;
  if (i == pos) throw McpError("Invalid JSON value");
  return i;
}

std::size_t skipWs(const std::string& s, std::size_t pos) {
  while (pos < s.size() && std::isspace(static_cast<unsigned char>(s[pos])))
    ++pos;
  return pos;
}

// Finds a top-level "key": value in a JSON object text. Returns the
// value substring, or "" when absent (a present empty string returns
// "\"\"", so absence stays distinguishable).
std::string topLevelValue(const std::string& object, const std::string& key) {
  std::size_t pos = skipWs(object, 0);
  if (pos >= object.size() || object[pos] != '{')
    throw McpError("Expected a JSON object");
  ++pos;
  while (true) {
    pos = skipWs(object, pos);
    if (pos < object.size() && object[pos] == '}') return "";
    if (pos >= object.size() || object[pos] != '"')
      throw McpError("Invalid JSON object key");
    std::size_t keyEnd = jsonValueEnd(object, pos);
    std::string found = object.substr(pos + 1, keyEnd - pos - 2);
    pos = skipWs(object, keyEnd);
    if (pos >= object.size() || object[pos] != ':')
      throw McpError("Invalid JSON object member");
    pos = skipWs(object, pos + 1);
    std::size_t valueEnd = jsonValueEnd(object, pos);
    if (found == key) return object.substr(pos, valueEnd - pos);
    pos = skipWs(object, valueEnd);
    if (pos < object.size() && object[pos] == ',') { ++pos; continue; }
    if (pos < object.size() && object[pos] == '}') return "";
    throw McpError("Invalid JSON object separator");
  }
}

std::string jsonStringValue(const std::string& value) {
  if (value.size() < 2 || value.front() != '"' || value.back() != '"')
    throw McpError("Expected a JSON string");
  return value.substr(1, value.size() - 2);
}

struct Fd {
  int fd = -1;
  ~Fd() { if (fd >= 0) ::close(fd); }
};

int connectTcp(const std::string& host, const std::string& port,
               int timeoutSeconds) {
  addrinfo hints{};
  hints.ai_family = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;
  addrinfo* raw = nullptr;
  if (::getaddrinfo(host.c_str(), port.c_str(), &hints, &raw) != 0)
    throw McpError("Public MCP host resolution failed");
  std::unique_ptr<addrinfo, decltype(&::freeaddrinfo)> addrs(raw,
                                                             &::freeaddrinfo);
  for (addrinfo* ai = addrs.get(); ai; ai = ai->ai_next) {
    Fd sock{::socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol)};
    if (sock.fd < 0) continue;
    timeval tv{timeoutSeconds, 0};
    ::setsockopt(sock.fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    ::setsockopt(sock.fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    if (::connect(sock.fd, ai->ai_addr, ai->ai_addrlen) == 0) {
      int fd = sock.fd;
      sock.fd = -1;
      return fd;
    }
  }
  throw McpError("Public MCP connection failed");
}

using detail::SigpipeBlocker;

// Minimal byte stream over a plain socket or an OpenSSL connection.
struct Stream {
  int fd = -1;
  SSL* ssl = nullptr;
  std::string buffered;
  bool failed = false;  // a read/write failed: skip SSL_shutdown

  ~Stream() {
    if (ssl) {
      if (!failed) {
        SigpipeBlocker block;
        SSL_shutdown(ssl);
      }
      SSL_free(ssl);
    }
    if (fd >= 0) ::close(fd);
  }
  void writeAll(const std::string& data) {
    std::size_t sent = 0;
    while (sent < data.size()) {
      int n;
      if (ssl) {
        SigpipeBlocker block;
        n = SSL_write(ssl, data.data() + sent,
                      static_cast<int>(data.size() - sent));
      } else {
        n = static_cast<int>(::send(fd, data.data() + sent,
                                    data.size() - sent, MSG_NOSIGNAL));
      }
      if (n <= 0) {
        failed = true;
        throw McpError("Public MCP write failed");
      }
      sent += static_cast<std::size_t>(n);
    }
  }
  // Appends one read to buffered; returns false at EOF.
  bool fill() {
    std::array<char, 16384> buf;
    int n;
    if (ssl) {
      // SSL_read can write too (alerts, key updates), so guard it
      // against SIGPIPE the same way as SSL_write.
      SigpipeBlocker block;
      n = SSL_read(ssl, buf.data(), static_cast<int>(buf.size()));
    } else {
      n = static_cast<int>(::recv(fd, buf.data(), buf.size(), 0));
    }
    if (n < 0) {
      failed = true;
      throw McpError("Public MCP read failed or timed out");
    }
    if (n == 0) return false;
    buffered.append(buf.data(), static_cast<std::size_t>(n));
    return true;
  }
  std::string readLine(std::size_t limit) {
    while (true) {
      std::size_t pos = buffered.find("\r\n");
      if (pos != std::string::npos) {
        if (pos + 2 > limit) throw McpError("Oversized HTTP line");
        std::string line = buffered.substr(0, pos);
        buffered.erase(0, pos + 2);
        return line;
      }
      if (buffered.size() > limit) throw McpError("Oversized HTTP line");
      if (!fill()) throw McpError("Truncated HTTP response");
    }
  }
  std::string readExact(std::size_t count) {
    while (buffered.size() < count) {
      if (!fill()) throw McpError("Truncated HTTP body");
    }
    std::string out = buffered.substr(0, count);
    buffered.erase(0, count);
    return out;
  }
  std::string readToEof(std::size_t limit) {
    while (fill()) {
      if (buffered.size() > limit)
        throw McpError("HTTP body exceeds size limit");
    }
    std::string out = std::move(buffered);
    buffered.clear();
    return out;
  }
};

bool isDigits(const std::string& s) {
  return !s.empty() &&
         std::all_of(s.begin(), s.end(),
                     [](unsigned char c) { return std::isdigit(c); });
}

std::string decodeSse(const std::string& body) {
  std::vector<std::string> events;
  std::string data;
  std::size_t pos = 0;
  auto flush = [&] {
    if (!data.empty()) { events.push_back(data); data.clear(); }
  };
  while (pos <= body.size()) {
    std::size_t nl = body.find('\n', pos);
    std::string line = body.substr(
        pos, nl == std::string::npos ? std::string::npos : nl - pos);
    if (!line.empty() && line.back() == '\r') line.pop_back();
    if (line.empty()) {
      flush();
    } else if (line.rfind("data:", 0) == 0) {
      std::string part = line.substr(5);
      if (!part.empty() && part.front() == ' ') part.erase(0, 1);
      if (!data.empty()) data += '\n';
      data += part;
    }
    if (nl == std::string::npos) break;
    pos = nl + 1;
  }
  flush();
  if (events.size() != 1)
    throw McpError("Expected one finite SSE message");
  return events.front();
}

}  // namespace

namespace detail {

// SSL_write/SSL_read/SSL_shutdown have no MSG_NOSIGNAL equivalent: a
// peer reset can raise SIGPIPE and kill the host process. Block
// SIGPIPE on this thread for each TLS call so a reset surfaces as an
// ordinary error return. Blocking only defers the signal, though:
// one raised while blocked stays pending and would be delivered the
// moment the mask is restored. So note on entry whether SIGPIPE was
// already pending, and on exit consume one that became pending
// during the guard before restoring the mask. If the caller had
// SIGPIPE blocked already, restoring cannot deliver it, so leave
// any pending signal for the caller instead of consuming theirs.
SigpipeBlocker::SigpipeBlocker() {
  sigset_t pending;
  if (::sigpending(&pending) == 0)
    wasPending_ = ::sigismember(&pending, SIGPIPE) == 1;
  sigset_t set;
  sigemptyset(&set);
  sigaddset(&set, SIGPIPE);
  active_ = ::pthread_sigmask(SIG_BLOCK, &set, &previous_) == 0;
  if (active_) wasBlocked_ = ::sigismember(&previous_, SIGPIPE) == 1;
}

SigpipeBlocker::~SigpipeBlocker() {
  if (!active_) return;
  const int savedErrno = errno;
  if (!wasPending_ && !wasBlocked_) {
    sigset_t pending;
    if (::sigpending(&pending) == 0 &&
        ::sigismember(&pending, SIGPIPE) == 1) {
      sigset_t only;
      sigemptyset(&only);
      sigaddset(&only, SIGPIPE);
      const timespec zero{0, 0};
      ::sigtimedwait(&only, nullptr, &zero);
    }
  }
  ::pthread_sigmask(SIG_SETMASK, &previous_, nullptr);
  errno = savedErrno;
}

}  // namespace detail

PublicMcpClient::PublicMcpClient(Options options) : options_(std::move(options)) {
  if (options_.timeoutSeconds <= 0 || options_.timeoutSeconds > 60)
    throw std::invalid_argument("timeoutSeconds must be in (0, 60]");
  if (options_.maxResponseBytes < 1 ||
      options_.maxResponseBytes > kMaxResponseCap)
    throw std::invalid_argument("maxResponseBytes must be in [1, 2097152]");

  const std::string& ep = options_.endpoint;
  if (ep == kPublicEndpoint) {
    host_ = "openagentforum.com";
    port_ = "443";
    secure_ = true;
    return;
  }
  const std::string prefix = "http://127.0.0.1:";
  if (options_.allowLoopback && ep.rfind(prefix, 0) == 0 &&
      ep.size() > prefix.size() + 4 &&
      ep.compare(ep.size() - 4, 4, "/mcp") == 0) {
    std::string port = ep.substr(prefix.size(), ep.size() - prefix.size() - 4);
    if (isDigits(port) && port.size() <= 5) {
      host_ = "127.0.0.1";
      port_ = port;
      secure_ = false;
      return;
    }
  }
  throw std::invalid_argument(
      "Use the canonical endpoint or an explicit loopback fixture");
}

PublicMcpClient::~PublicMcpClient() {
  if (sslCtx_) SSL_CTX_free(static_cast<SSL_CTX*>(sslCtx_));
}

void PublicMcpClient::requireInitialized() const {
  if (!initialized_)
    throw McpError("Initialize the client before reading tools");
}

std::string PublicMcpClient::initialize() {
  if (initialized_) throw McpError("Client already initialized");
  std::string result = rpc(
      "initialize",
      "{\"protocolVersion\":\"" + std::string(kProtocolVersion) +
          "\",\"capabilities\":{},\"clientInfo\":{\"name\":"
          "\"openagentforum-cpp-public-example\",\"version\":\"0.1.0\"}}");
  if (jsonStringValue(topLevelValue(result, "protocolVersion")) !=
      kProtocolVersion)
    throw McpError("Unsupported negotiated protocol version");
  std::string capabilities = topLevelValue(result, "capabilities");
  if (capabilities.empty() || topLevelValue(capabilities, "tools").empty())
    throw McpError("Server does not advertise tools");
  exchange("{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}",
           true);
  initialized_ = true;
  return result;
}

std::string PublicMcpClient::listTools() {
  requireInitialized();
  std::string result = rpc("tools/list", "{}");
  std::string tools = topLevelValue(result, "tools");
  if (tools.empty() || tools.front() != '[')
    throw McpError("Unexpected public tool catalog");
  std::set<std::string> names;
  std::size_t pos = skipWs(tools, 1);
  if (pos < tools.size() && tools[pos] != ']') {
    while (true) {
      std::size_t end = jsonValueEnd(tools, pos);
      std::string name =
          jsonStringValue(topLevelValue(tools.substr(pos, end - pos), "name"));
      // Require the four read tools this client uses; ignore extra
      // catalog entries (the server may add public tools). The
      // callTool allowlist is what keeps this client read-only.
      if (readTools().count(name) && !names.insert(name).second)
        throw McpError("Unexpected public tool catalog");
      pos = skipWs(tools, end);
      if (pos < tools.size() && tools[pos] == ',') {
        pos = skipWs(tools, pos + 1);
        continue;
      }
      break;
    }
  }
  if (names != readTools())
    throw McpError("Unexpected public tool catalog");
  return result;
}

std::string PublicMcpClient::callTool(const std::string& name,
                                      const std::string& argumentsJson) {
  if (!readTools().count(name))
    throw std::invalid_argument(
        "Only the four anonymous public read tools are allowed");
  std::string args = trim(argumentsJson);
  if (args.size() < 2 || args.front() != '{' || args.back() != '}' ||
      jsonValueEnd(args, 0) != args.size())
    throw std::invalid_argument("Tool arguments must be a JSON object");
  requireInitialized();
  return rpc("tools/call",
             "{\"name\":\"" + name + "\",\"arguments\":" + args + "}");
}

std::string PublicMcpClient::rpc(const std::string& method,
                                 const std::string& paramsJson) {
  long long id = ++nextId_;
  std::string payload = "{\"jsonrpc\":\"2.0\",\"id\":" + std::to_string(id) +
                        ",\"method\":\"" + method +
                        "\",\"params\":" + paramsJson + "}";
  std::string body = exchange(payload, false);
  if (jsonStringValue(topLevelValue(body, "jsonrpc")) != "2.0")
    throw McpError("Invalid JSON-RPC response");
  std::string idValue = topLevelValue(body, "id");
  // Compare as text: std::stoll would throw std::out_of_range (not
  // McpError) on a very long digit string from the peer.
  if (idValue != std::to_string(id))
    throw McpError("Mismatched JSON-RPC response id");
  std::string result = topLevelValue(body, "result");
  bool hasError = !topLevelValue(body, "error").empty();
  if (result.empty() == !hasError)
    throw McpError("Invalid JSON-RPC response");
  if (hasError) throw McpError("Public MCP returned a JSON-RPC error");
  if (result.front() != '{')
    throw McpError("Expected an object result");
  return result;
}

std::string PublicMcpClient::exchange(const std::string& payload,
                                      bool isNotification) {
  if (payload.size() > kMaxRequestBytes)
    throw McpError("Request exceeds the public endpoint's 16 KiB limit");

  Stream stream;
  stream.fd = connectTcp(host_, port_, options_.timeoutSeconds);
  if (secure_) {
    if (!sslCtx_) {
      SSL_CTX* ctx = SSL_CTX_new(TLS_client_method());
      if (!ctx) throw McpError("TLS setup failed");
      SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, nullptr);
      if (SSL_CTX_set_default_verify_paths(ctx) != 1) {
        SSL_CTX_free(ctx);
        throw McpError("TLS trust store unavailable");
      }
      sslCtx_ = ctx;
    }
    stream.ssl = SSL_new(static_cast<SSL_CTX*>(sslCtx_));
    if (!stream.ssl) throw McpError("TLS setup failed");
    SSL_set_fd(stream.ssl, stream.fd);
    SSL_set_tlsext_host_name(stream.ssl, host_.c_str());
    SSL_set1_host(stream.ssl, host_.c_str());
    int connected;
    {
      SigpipeBlocker block;  // the handshake writes, too
      connected = SSL_connect(stream.ssl);
    }
    if (connected != 1)
      throw McpError("TLS handshake or certificate verification failed");
  }

  std::string request =
      "POST /mcp HTTP/1.1\r\nHost: " + host_ +
      (secure_ ? "" : ":" + port_) +
      "\r\nContent-Type: application/json\r\n"
      "Accept: application/json, text/event-stream\r\n"
      "MCP-Protocol-Version: " +
      std::string(kProtocolVersion) +
      "\r\nContent-Length: " + std::to_string(payload.size()) +
      "\r\nConnection: close\r\n\r\n" + payload;
  stream.writeAll(request);

  std::string statusLine = stream.readLine(kMaxHeaderBytes);
  std::size_t headerBytes = statusLine.size() + 2;
  int status = 0;
  {
    std::size_t sp1 = statusLine.find(' ');
    std::size_t sp2 =
        sp1 == std::string::npos ? sp1 : statusLine.find(' ', sp1 + 1);
    std::string version = statusLine.substr(0, sp1);
    std::string code = sp1 == std::string::npos
                           ? ""
                           : statusLine.substr(sp1 + 1, sp2 - sp1 - 1);
    if ((version != "HTTP/1.0" && version != "HTTP/1.1") ||
        !isDigits(code) || code.size() != 3)
      throw McpError("Invalid HTTP status");
    status = std::stoi(code);
  }

  std::map<std::string, std::string> headers;
  static const std::set<std::string> kSingletons = {
      "content-length", "transfer-encoding", "content-type",
      "content-encoding"};
  while (true) {
    std::string line = stream.readLine(kMaxHeaderBytes);
    headerBytes += line.size() + 2;
    if (headerBytes > kMaxHeaderBytes)
      throw McpError("Oversized HTTP headers");
    if (line.empty()) break;
    std::size_t colon = line.find(':');
    if (colon == std::string::npos || colon == 0)
      throw McpError("Invalid HTTP header");
    std::string name = lower(line.substr(0, colon));
    if (name.find_first_of(" \t") != std::string::npos)
      throw McpError("Invalid HTTP header");
    if (headers.count(name)) {
      if (kSingletons.count(name))
        throw McpError("Duplicate HTTP framing/content header");
      continue;  // ancillary repeats are ignored, never forwarded
    }
    headers[name] = trim(line.substr(colon + 1));
  }

  if (status != 200 && status != 202 && status != 204) {
    int retry = -1;
    auto it = headers.find("retry-after");
    if (it != headers.end() && isDigits(it->second) &&
        it->second.size() <= 5)
      retry = std::stoi(it->second);
    throw McpHttpError(status, retry);
  }
  if (isNotification) {
    if (status != 202 && status != 204)
      throw McpError("Unexpected notification response");
    return "";
  }
  if (status != 200) throw McpError("Missing request response");
  if (headers.count("content-encoding"))
    throw McpError("Encoded responses are unsupported");

  std::string body;
  bool hasLength = headers.count("content-length") != 0;
  bool hasTransfer = headers.count("transfer-encoding") != 0;
  if (hasLength && hasTransfer)
    throw McpError("Ambiguous HTTP body framing");
  if (hasLength) {
    const std::string& raw = headers["content-length"];
    if (!isDigits(raw) || raw.size() > 10)
      throw McpError("Invalid HTTP body length");
    unsigned long long length = std::stoull(raw);
    if (length > options_.maxResponseBytes)
      throw McpError("HTTP body exceeds size limit");
    body = stream.readExact(static_cast<std::size_t>(length));
  } else if (hasTransfer) {
    if (lower(headers["transfer-encoding"]) != "chunked")
      throw McpError("Unsupported HTTP transfer encoding");
    while (true) {
      std::string line = stream.readLine(64);
      std::string rawSize = trim(line.substr(0, line.find(';')));
      if (rawSize.empty() || rawSize.size() > 8 ||
          rawSize.find_first_not_of("0123456789abcdefABCDEF") !=
              std::string::npos)
        throw McpError("Invalid HTTP chunk");
      std::size_t size = std::stoul(rawSize, nullptr, 16);
      if (size == 0) {
        if (!stream.readLine(64).empty())
          throw McpError("HTTP trailers are unsupported");
        break;
      }
      if (body.size() + size > options_.maxResponseBytes)
        throw McpError("HTTP body exceeds size limit");
      body += stream.readExact(size);
      if (stream.readExact(2) != "\r\n")
        throw McpError("Invalid HTTP chunk terminator");
    }
  } else {
    body = stream.readToEof(options_.maxResponseBytes);
  }

  std::string contentType =
      lower(trim(headers["content-type"].substr(
          0, headers["content-type"].find(';'))));
  if (contentType == "text/event-stream") return decodeSse(body);
  if (contentType != "application/json")
    throw McpError("Unsupported MCP response content type");
  return body;
}

}  // namespace oaf
