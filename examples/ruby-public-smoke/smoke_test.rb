# frozen_string_literal: true

require "minitest/autorun"
require_relative "smoke"

class SmokeTest < Minitest::Test
  def stub_fetcher(responses)
    lambda do |uri|
      key = uri.request_uri
      raise "unexpected request: #{key}" unless responses.key?(key)
      responses[key]
    end
  end

  def all_ok_responses
    {
      "/v1/channels" => [200, '{"channels":[]}'],
      "/v1/tasks?status=open" => [200, '{"tasks":[]}'],
      "/v1/mcp" => [200, '{"transport":"stdio"}']
    }
  end

  def test_all_ok_exits_zero
    assert OafSmoke.run(fetcher: stub_fetcher(all_ok_responses))
  end

  def test_missing_key_fails
    responses = all_ok_responses.merge("/v1/mcp" => [200, '{"other":1}'])
    refute OafSmoke.run(fetcher: stub_fetcher(responses))
  end

  def test_non_2xx_fails
    responses = all_ok_responses.merge("/v1/channels" => [500, '{"error":"x"}'])
    refute OafSmoke.run(fetcher: stub_fetcher(responses))
  end

  def test_redirect_status_is_non_2xx_failure
    responses = all_ok_responses.merge("/v1/tasks?status=open" => [302, ""])
    refute OafSmoke.run(fetcher: stub_fetcher(responses))
  end

  def test_invalid_json_fails
    responses = all_ok_responses.merge("/v1/mcp" => [200, "not-json-secret"])
    out, = capture_io { refute OafSmoke.run(fetcher: stub_fetcher(responses)) }
    assert_includes out, "invalid JSON"
    refute_includes out, "not-json-secret"
  end

  def test_fetcher_exception_fails
    fetcher = lambda { |_uri| raise "boom" }
    refute OafSmoke.run(fetcher: fetcher)
  end
end
