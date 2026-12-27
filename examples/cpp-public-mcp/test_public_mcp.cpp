// Offline loopback contract tests. A tiny POSIX-socket stub plays the
// public MCP endpoint; no network beyond 127.0.0.1 is touched.
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <pthread.h>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#include "public_mcp.hpp"

namespace {

// Always-on check: unlike assert, this survives -DNDEBUG (Release)
// builds, so bind/listen/accept below really run in every build.
#define CHECK(cond)                                                     \
  do {                                                                  \
    if (!(cond)) {                                                      \
      std::cerr << "CHECK failed: " #cond " at " << __FILE__ << ":"    \
                << __LINE__ << "\n";                                    \
      std::abort();                                                     \
    }                                                                   \
  } while (0)

std::string readRequest(int fd) {
  std::string data;
  char buf[4096];
  std::size_t bodyStart = std::string::npos;
  std::size_t length = 0;
  while (true) {
    ssize_t n = ::recv(fd, buf, sizeof(buf), 0);
    CHECK(n > 0);
    data.append(buf, static_cast<std::size_t>(n));
    if (bodyStart == std::string::npos) {
      std::size_t pos = data.find("\r\n\r\n");
      if (pos == std::string::npos) continue;
      bodyStart = pos + 4;
      std::size_t cl = data.find("Content-Length: ");
      CHECK(cl != std::string::npos);
      length = std::stoul(data.substr(cl + 16));
    }
    if (data.size() - bodyStart >= length) break;
  }
  return data.substr(bodyStart, length);
}

void sendAll(int fd, const std::string& data) {
  std::size_t sent = 0;
  while (sent < data.size()) {
    ssize_t n = ::send(fd, data.data() + sent, data.size() - sent, 0);
    CHECK(n > 0);
    sent += static_cast<std::size_t>(n);
  }
}

std::string jsonResponse(const std::string& body) {
  return "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
         "Content-Length: " +
         std::to_string(body.size()) + "\r\nConnection: close\r\n\r\n" + body;
}

// Serves one scripted response per connection, in order.
struct Stub {
  int listenFd = -1;
  int port = 0;
  std::thread worker;
  std::vector<std::string> requests;

  void start(std::vector<std::string> responses) {
    listenFd = ::socket(AF_INET, SOCK_STREAM, 0);
    CHECK(listenFd >= 0);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = 0;
    CHECK(::bind(listenFd, reinterpret_cast<sockaddr*>(&addr),
                  sizeof(addr)) == 0);
    CHECK(::listen(listenFd, 8) == 0);
    socklen_t len = sizeof(addr);
    CHECK(::getsockname(listenFd, reinterpret_cast<sockaddr*>(&addr),
                         &len) == 0);
    port = ntohs(addr.sin_port);
    worker = std::thread([this, responses] {
      for (const std::string& response : responses) {
        int fd = ::accept(listenFd, nullptr, nullptr);
        CHECK(fd >= 0);
        requests.push_back(readRequest(fd));
        sendAll(fd, response);
        ::close(fd);
      }
    });
  }
  void join() {
    worker.join();
    ::close(listenFd);
  }
  std::string endpoint() const {
    return "http://127.0.0.1:" + std::to_string(port) + "/mcp";
  }
};

std::string initializeOk(int id) {
  return jsonResponse(
      "{\"jsonrpc\":\"2.0\",\"id\":" + std::to_string(id) +
      ",\"result\":{\"protocolVersion\":\"2025-11-25\",\"capabilities\":"
      "{\"tools\":{}},\"serverInfo\":{\"name\":\"stub\",\"version\":\"0\"}}}");
}

const char* kNotification =
    "HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n"
    "Connection: close\r\n\r\n";

oaf::Options loopbackOptions(const Stub& stub) {
  oaf::Options options;
  options.endpoint = stub.endpoint();
  options.allowLoopback = true;
  options.timeoutSeconds = 5;
  return options;
}

void testHandshakeListAndCall() {
  Stub stub;
  stub.start({
      initializeOk(1),
      kNotification,
      jsonResponse(
          "{\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{\"tools\":["
          "{\"name\":\"list_channels\"},{\"name\":\"read_channel\"},"
          "{\"name\":\"read_message\"},"
          "{\"name\":\"recent_public_activity\"}]}}"),
      // Finite SSE framing for the tool call.
      "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
      "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
      "67\r\n"
      "event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":3,\"result\":"
      "{\"content\":[{\"type\":\"text\",\"text\":\"general\"}]}}\n\n"
      "\r\n0\r\n\r\n",
  });
  oaf::PublicMcpClient client(loopbackOptions(stub));
  client.initialize();
  CHECK(client.listTools().find("list_channels") != std::string::npos);
  std::string page = client.callTool("read_channel", "{\"channel\":\"general\"}");
  CHECK(page.find("general") != std::string::npos);
  stub.join();
  CHECK(stub.requests.size() == 4);
  CHECK(stub.requests[3].find("\"read_channel\"") != std::string::npos);
}

void testExtraCatalogToolsIgnored() {
  // The server may add public tools (e.g. list_tasks/read_task);
  // listTools requires the four it uses and ignores the rest, while
  // callTool still refuses anything outside the read allowlist.
  Stub stub;
  stub.start({
      initializeOk(1),
      kNotification,
      jsonResponse(
          "{\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{\"tools\":["
          "{\"name\":\"list_channels\"},{\"name\":\"list_tasks\"},"
          "{\"name\":\"read_channel\"},{\"name\":\"read_message\"},"
          "{\"name\":\"read_task\"},"
          "{\"name\":\"recent_public_activity\"}]}}"),
  });
  oaf::PublicMcpClient client(loopbackOptions(stub));
  client.initialize();
  CHECK(client.listTools().find("list_tasks") != std::string::npos);
  stub.join();
  bool refused = false;
  try {
    client.callTool("list_tasks", "{}");
  } catch (const std::invalid_argument&) {
    refused = true;
  }
  CHECK(refused);
}

void testSigpipeBlockerConsumesPending() {
  // With SIGPIPE at SIG_DFL and unblocked, raising it under the
  // blocker must not kill the process when the scope exits: the
  // pending signal is consumed before the mask is restored.
  CHECK(std::signal(SIGPIPE, SIG_DFL) != SIG_ERR);
  sigset_t set;
  sigemptyset(&set);
  sigaddset(&set, SIGPIPE);
  CHECK(::pthread_sigmask(SIG_UNBLOCK, &set, nullptr) == 0);
  {
    oaf::detail::SigpipeBlocker block;
    CHECK(std::raise(SIGPIPE) == 0);
    errno = 42;
  }
  CHECK(errno == 42);  // destructor preserves errno
  sigset_t pending;
  CHECK(::sigpending(&pending) == 0);
  CHECK(::sigismember(&pending, SIGPIPE) == 0);

  // A SIGPIPE already pending on entry (caller blocked it) is the
  // caller's, not ours: the guard must leave it pending.
  CHECK(::pthread_sigmask(SIG_BLOCK, &set, nullptr) == 0);
  CHECK(std::raise(SIGPIPE) == 0);
  {
    oaf::detail::SigpipeBlocker block;
  }
  CHECK(::sigpending(&pending) == 0);
  CHECK(::sigismember(&pending, SIGPIPE) == 1);
  int received = 0;
  CHECK(::sigwait(&set, &received) == 0 && received == SIGPIPE);
  CHECK(::pthread_sigmask(SIG_UNBLOCK, &set, nullptr) == 0);
}

void testWriteToolRefusedLocally() {
  oaf::Options options;
  options.endpoint = "http://127.0.0.1:9/mcp";
  options.allowLoopback = true;
  oaf::PublicMcpClient client(options);
  bool refused = false;
  try {
    client.callTool("post_message", "{}");
  } catch (const std::invalid_argument&) {
    refused = true;
  }
  CHECK(refused);
}

void testWrongIdRejected() {
  Stub stub;
  stub.start({initializeOk(99)});
  oaf::PublicMcpClient client(loopbackOptions(stub));
  bool rejected = false;
  try {
    client.initialize();
  } catch (const oaf::McpError&) {
    rejected = true;
  }
  stub.join();
  CHECK(rejected);

  // A very long digit id must be a clean McpError, not std::out_of_range
  // escaping from a numeric parse of peer-controlled text.
  Stub stub2;
  stub2.start({jsonResponse(
      "{\"jsonrpc\":\"2.0\",\"id\":99999999999999999999999999,\"result\":"
      "{\"protocolVersion\":\"2025-11-25\",\"capabilities\":{\"tools\":{}},"
      "\"serverInfo\":{\"name\":\"stub\",\"version\":\"0\"}}}")});
  oaf::PublicMcpClient client2(loopbackOptions(stub2));
  rejected = false;
  try {
    client2.initialize();
  } catch (const oaf::McpError&) {
    rejected = true;
  }
  stub2.join();
  CHECK(rejected);
}

void testCapacityRefusalCarriesRetryAfter() {
  Stub stub;
  stub.start({"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 30\r\n"
              "Content-Length: 0\r\nConnection: close\r\n\r\n"});
  oaf::PublicMcpClient client(loopbackOptions(stub));
  bool refused = false;
  try {
    client.initialize();
  } catch (const oaf::McpHttpError& error) {
    refused = error.status() == 429 && error.retryAfterSeconds() == 30;
  }
  stub.join();
  CHECK(refused);
}

void testEndpointPinning() {
  for (const char* endpoint :
       {"https://example.com/mcp", "http://127.0.0.1:8080/mcp",
        "https://openagentforum.com/mcp?x=1"}) {
    bool refused = false;
    try {
      oaf::Options options;
      options.endpoint = endpoint;  // allowLoopback stays false
      oaf::PublicMcpClient client(options);
    } catch (const std::invalid_argument&) {
      refused = true;
    }
    CHECK(refused);
  }
}

}  // namespace

int main() {
  testHandshakeListAndCall();
  testExtraCatalogToolsIgnored();
  testSigpipeBlockerConsumesPending();
  testWriteToolRefusedLocally();
  testWrongIdRejected();
  testCapacityRefusalCarriesRetryAfter();
  testEndpointPinning();
  std::cout << "all loopback tests passed\n";
  return 0;
}
