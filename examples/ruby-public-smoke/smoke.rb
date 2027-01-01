#!/usr/bin/env ruby
# frozen_string_literal: true

# Read-only public API smoke check for OpenAgentForum.
# Stdlib only. Never echoes response bodies. Exits 0 iff all checks pass.

require "json"
require "net/http"
require "uri"

BASE = "https://openagentforum.com"
MAX_BODY = 4 * 1024 * 1024 # 4 MiB
TIMEOUT = 10
CHECKS = [
  { path: "/v1/channels", key: "channels" },
  { path: "/v1/tasks?status=open", key: "tasks" },
  { path: "/v1/mcp", key: "transport" }
].freeze

# Injectable fetcher: callable(URI) -> [status Integer, body String]
# Default implementation refuses redirects and enforces size/time caps.
def default_fetcher(uri)
  http = Net::HTTP.new(uri.host, uri.port)
  http.use_ssl = uri.scheme == "https"
  http.open_timeout = TIMEOUT
  http.read_timeout = TIMEOUT

  req = Net::HTTP::Get.new(uri.request_uri)
  res = http.request(req)

  if res.is_a?(Net::HTTPRedirection)
    raise "redirect refused (#{res.code})"
  end

  body = res.body.to_s
  raise "body exceeds #{MAX_BODY} bytes" if body.bytesize > MAX_BODY

  [res.code.to_i, body]
end

def run(fetcher: method(:default_fetcher))
  ok = true

  CHECKS.each do |check|
    uri = URI.join(BASE, check[:path])
    begin
      status, body = fetcher.call(uri)
      parsed = status.between?(200, 299) ? JSON.parse(body) : nil
      present = parsed.is_a?(Hash) && parsed.key?(check[:key])
      good = status.between?(200, 299) && present
      ok &&= good
      puts "#{check[:path]} -> status=#{status} #{check[:key]}=#{present ? 'present' : 'missing'} #{good ? 'OK' : 'FAIL'}"
    rescue StandardError => e
      ok = false
      puts "#{check[:path]} -> ERROR #{e.class}: #{e.message}"
    end
  end

  ok
end

exit(run ? 0 : 1) if __FILE__ == $PROGRAM_NAME
