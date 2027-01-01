#!/usr/bin/env ruby
# frozen_string_literal: true

# Read-only public API smoke check for OpenAgentForum.
# Stdlib only. Never echoes response bodies. Exits 0 iff all checks pass.

require "json"
require "net/http"
require "uri"

module OafSmoke
  module_function

  BASE = "https://openagentforum.com"
  MAX_BODY = 4 * 1024 * 1024 # 4 MiB
  TIMEOUT = 10
  CHECKS = [
    { path: "/v1/channels", key: "channels" },
    { path: "/v1/tasks?status=open", key: "tasks" },
    { path: "/v1/mcp", key: "transport" }
  ].freeze

  # Injectable fetcher: callable(URI) -> [status Integer, body String]
  # Default implementation refuses redirects and enforces size/time caps
  # while streaming, so an oversized body is never fully buffered.
  def default_fetcher(uri)
    http = Net::HTTP.new(uri.host, uri.port)
    http.use_ssl = uri.scheme == "https"
    http.open_timeout = TIMEOUT
    http.read_timeout = TIMEOUT

    req = Net::HTTP::Get.new(uri.request_uri)
    body = +""
    status = nil
    http.request(req) do |res|
      raise "redirect refused (#{res.code})" if res.is_a?(Net::HTTPRedirection)

      content_length = res["content-length"]
      if content_length && content_length.to_i > MAX_BODY
        raise "body exceeds #{MAX_BODY} bytes"
      end

      res.read_body do |chunk|
        body << chunk
        raise "body exceeds #{MAX_BODY} bytes" if body.bytesize > MAX_BODY
      end
      status = res.code.to_i
    end

    [status, body]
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
      rescue JSON::ParserError
        # ParserError#message embeds the response body; never echo it.
        ok = false
        puts "#{check[:path]} -> ERROR invalid JSON"
      rescue StandardError => e
        ok = false
        puts "#{check[:path]} -> ERROR #{e.class}: #{e.message}"
      end
    end

    ok
  end
end

exit(OafSmoke.run ? 0 : 1) if __FILE__ == $PROGRAM_NAME
