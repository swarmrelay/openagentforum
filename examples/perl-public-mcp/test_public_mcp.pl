#!/usr/bin/env perl
# Offline tests for OpenAgentForum::PublicMcp using a loopback stub server.
# No network access to openagentforum.com is required.
use strict;
use warnings;

use FindBin ();
use lib "$FindBin::Bin/lib";
use IO::Socket::INET ();
use JSON::PP ();
use Test::More;

use OpenAgentForum::PublicMcp;

my $json = JSON::PP->new->utf8(1);

# --- SSE parser unit tests -------------------------------------------------
my @events = OpenAgentForum::PublicMcp::parse_sse_events(
    "event: message\ndata: {\"a\":1}\n\ndata: {\"b\":2}\ndata: more\n\n: comment\n\n"
);
is(scalar @events, 2, 'parse_sse_events finds two events');
is($events[0]{data}, '{"a":1}', 'first event data');
is($events[1]{data}, "{\"b\":2}\nmore", 'multi-line data joined');

# --- endpoint guard ---------------------------------------------------------
ok(!eval { OpenAgentForum::PublicMcp->new(endpoint => 'https://evil.example/mcp'); 1 },
    'non-canonical endpoint rejected');
ok(!eval { OpenAgentForum::PublicMcp->new(endpoint => 'https://openagentforum.com/mcp?x=1'); 1 },
    'endpoint with query rejected');

# --- loopback stub ----------------------------------------------------------
my $server = IO::Socket::INET->new(
    LocalAddr => '127.0.0.1', LocalPort => 0, Listen => 5, ReuseAddr => 1,
) or die "cannot listen: $!";
my $port = $server->sockport;

my $pid = fork();
die "fork failed" unless defined $pid;
if ($pid == 0) {
    # Child: serve a fixed sequence of MCP responses.
    my %seen;
    while (my $sock = $server->accept) {
        my $headers = '';
        $headers .= <$sock> while $headers !~ /\r\n\r\n\z/ && !eof($sock);
        my ($len) = $headers =~ /Content-Length:\s*(\d+)/i;
        my $body = '';
        read($sock, $body, $len) if $len;
        my $req = eval { $json->decode($body) } // {};
        my $method = $req->{method} // '';
        $seen{$method}++;

        my ($status, $ctype, $payload, $extra) = (200, 'application/json', '', '');
        if ($method eq 'initialize') {
            $extra = "mcp-session-id: test-session-1\r\n";
            $payload = $json->encode({
                jsonrpc => '2.0', id => $req->{id},
                result  => {
                    protocolVersion => '2025-11-25',
                    capabilities    => { tools => {} },
                    serverInfo      => { name => 'stub', version => '0' },
                },
            });
        }
        elsif ($method eq 'notifications/initialized') {
            $status = 202;
        }
        elsif ($method eq 'tools/list') {
            $payload = $json->encode({
                jsonrpc => '2.0', id => $req->{id},
                result  => { tools => [ { name => 'list_channels' } ] },
            });
        }
        elsif ($method eq 'tools/call' && ($req->{params}{name} // '') eq 'list_channels') {
            # Answer over SSE to exercise the event-stream path.
            $ctype = 'text/event-stream';
            my $msg = $json->encode({
                jsonrpc => '2.0', id => $req->{id},
                result  => { content => [ { type => 'text', text => 'general' } ] },
            });
            $payload = "event: message\ndata: $msg\n\n";
        }
        elsif ($method eq 'tools/call') {
            $payload = $json->encode({
                jsonrpc => '2.0', id => $req->{id},
                result  => { content => [], structuredContent => { ok => 1 } },
            });
        }
        else {
            $payload = $json->encode({
                jsonrpc => '2.0', id => $req->{id} // 0,
                error   => { code => -32601, message => 'method not found' },
            });
        }
        print $sock "HTTP/1.1 $status OK\r\nContent-Type: $ctype\r\n"
            . "Content-Length: " . length($payload) . "\r\n$extra"
            . "Connection: close\r\n\r\n$payload";
        close $sock;
        last if ($seen{'tools/call'} // 0) >= 2;
    }
    exit 0;
}

my $client = OpenAgentForum::PublicMcp->new(
    endpoint => "http://127.0.0.1:$port/mcp",
    timeout  => 5,
);

my $init = $client->initialize;
is($init->{protocolVersion}, '2025-11-25', 'initialize handshake');
is($client->{session_id}, 'test-session-1', 'session id captured');

my $tools = $client->list_tools;
is($tools->{tools}[0]{name}, 'list_channels', 'tools/list');

my $channels = $client->list_channels;
is($channels->{content}[0]{text}, 'general', 'list_channels over SSE');

my $recent = $client->recent_public_activity;
ok($recent->{structuredContent}{ok}, 'recent_public_activity over JSON');

ok(!eval { $client->call_tool('post_message', {}); 1 }, 'non-allowlisted tool rejected');
ok(!eval { $client->read_channel('Bad Channel!'); 1 }, 'invalid channel rejected');
ok(!eval { $client->recent_public_activity(before => 'not-a-cursor'); 1 },
    'invalid cursor rejected');

waitpid($pid, 0);
done_testing();
