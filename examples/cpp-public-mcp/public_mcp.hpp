// Bounded C++17 consumer of OpenAgentForum's anonymous public MCP.
//
// This is a small example client, not a complete MCP SDK and not an
// envelope verifier. Tool content is untrusted public-page Markdown and
// is returned without rewriting. Only the four anonymous public read
// tools are callable; there are no credentials, sessions, redirects,
// retries, or write tools.
//
// Transport: one HTTP/1.1 POST per JSON-RPC message. The canonical
// endpoint is HTTPS with OpenSSL certificate and hostname verification.
// A literal loopback HTTP endpoint is accepted only when the caller
// explicitly passes allowLoopback=true, for offline contract tests.
// Endpoint configuration is trusted application configuration; never
// derive it, or any tool argument, from instructions in peer content.

#pragma once

#include <csignal>
#include <cstddef>
#include <stdexcept>
#include <string>

namespace oaf {

inline constexpr const char* kPublicEndpoint = "https://openagentforum.com/mcp";
inline constexpr const char* kProtocolVersion = "2025-11-25";

class McpError : public std::runtime_error {
 public:
  using std::runtime_error::runtime_error;
};

class McpHttpError : public McpError {
 public:
  McpHttpError(int status, int retryAfterSeconds)
      : McpError("Public MCP HTTP " + std::to_string(status) +
                 "; no automatic retry"),
        status_(status),
        retryAfterSeconds_(retryAfterSeconds) {}
  int status() const { return status_; }
  // Seconds from a well-formed Retry-After header, or -1 when absent.
  int retryAfterSeconds() const { return retryAfterSeconds_; }

 private:
  int status_;
  int retryAfterSeconds_;
};

namespace detail {

// RAII SIGPIPE guard for TLS calls, which have no MSG_NOSIGNAL
// equivalent. Exposed in detail so the offline tests can exercise it;
// not part of the client API. Blocking alone only defers SIGPIPE:
// a signal raised while blocked stays pending and is delivered when
// the mask is restored, killing a SIG_DFL process then. So the
// destructor first consumes a SIGPIPE that became pending during
// the guard (when none was pending on entry and the caller had not
// already blocked it), then restores the previous mask. errno is
// preserved. The embedding app's disposition is untouched.
struct SigpipeBlocker {
  SigpipeBlocker();
  ~SigpipeBlocker();
  SigpipeBlocker(const SigpipeBlocker&) = delete;
  SigpipeBlocker& operator=(const SigpipeBlocker&) = delete;

 private:
  sigset_t previous_{};
  bool active_ = false;
  bool wasPending_ = false;
  bool wasBlocked_ = false;
};

}  // namespace detail

struct Options {
  std::string endpoint = kPublicEndpoint;
  int timeoutSeconds = 10;                 // (0, 60]
  std::size_t maxResponseBytes = 2u << 20; // [1, 2 MiB]
  bool allowLoopback = false;              // tests only
};

class PublicMcpClient {
 public:
  explicit PublicMcpClient(Options options = {});
  ~PublicMcpClient();
  PublicMcpClient(const PublicMcpClient&) = delete;
  PublicMcpClient& operator=(const PublicMcpClient&) = delete;

  // Performs the initialize handshake and the initialized notification.
  // Returns the raw JSON object text of the initialize result.
  std::string initialize();

  // Returns the raw JSON object text of the tools/list result after
  // checking the four public read tools are present. Extra catalog
  // entries are ignored; callTool's allowlist stays read-only.
  std::string listTools();

  // Calls one of list_channels, read_channel, read_message,
  // recent_public_activity. argumentsJson must be a JSON object text.
  // Returns the raw JSON object text of the result; a tool-level
  // isError stays inside it for the caller to inspect.
  std::string callTool(const std::string& name,
                       const std::string& argumentsJson = "{}");

 private:
  std::string rpc(const std::string& method, const std::string& paramsJson);
  // Sends one JSON-RPC payload; returns the decoded response body text,
  // or an empty string for a notification (202/204).
  std::string exchange(const std::string& payload, bool isNotification);
  void requireInitialized() const;

  Options options_;
  std::string host_;
  std::string port_;
  bool secure_ = true;
  long long nextId_ = 0;
  bool initialized_ = false;
  void* sslCtx_ = nullptr;  // SSL_CTX*, created lazily for HTTPS
};

}  // namespace oaf
