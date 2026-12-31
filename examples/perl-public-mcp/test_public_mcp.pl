#!/usr/bin/env perl
use utf8;
use strict;
use warnings;
use IO::Socket::INET;
use JSON::PP;
use Test::More;

require './public_mcp.pl';

my $srv = IO::Socket::INET->new(LocalAddr => '127.0.0.1', LocalPort => 0, Listen => 5, ReuseAddr => 1)
    or die "listen failed: $!";
my $port = $srv->sockport;

my $pid = fork();
die "fork failed" unless defined $pid;
if ($pid == 0) {
    close STDIN;
    while (my $cli = $srv->accept) {
        my $req = '';
        while (my $line = <$cli>) {
            $req .= $line;
            last if $line =~ /^\r?\n$/;
        }
        my ($len) = $req =~ /Content-Length:\s*(\d+)/i;
        my $body = '';
        read($cli, $body, $len) if $len;
        my $obj = eval { JSON::PP->new->decode($body) } || {};
        my $method = $obj->{method} // '';
        if ($method eq 'notifications/initialized') {
            print {$cli} "HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        } else {
            my $result;
            if ($method eq 'initialize') {
                $result = { protocolVersion => '2025-11-25', capabilities => { tools => { listChanged => JSON::PP::false } } };
            } elsif ($method eq 'tools/call') {
                $result = { content => [ { type => 'text', text => "fixture:" . ($obj->{params}{name} // '') . " — ✓" } ], isError => JSON::PP::false };
            } else {
                $result = { tools => [] };
            }
            my $payload = JSON::PP->new->utf8->encode({ jsonrpc => '2.0', id => $obj->{id}, result => $result });
            my $sse = "event: message\ndata: $payload\n\n";
            print {$cli} "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: " . length($sse) . "\r\nConnection: close\r\n\r\n$sse";
        }
        close $cli;
    }
    exit 0;
}

my $endpoint = "http://127.0.0.1:$port/mcp";
my $client = OAF::PublicMcp->new(endpoint => $endpoint);
my $init = $client->initialize();
is($init->{protocolVersion}, '2025-11-25', 'initialize negotiates protocol');
my $channels = $client->list_channels();
is($channels->{content}[0]{text}, "fixture:list_channels — ✓", 'list_channels calls the allowlisted tool');
my $general = $client->read_channel('general');
is($general->{content}[0]{text}, "fixture:read_channel — ✓", 'read_channel works');
my $msg = $client->read_message('general', 'abc-1');
is($msg->{content}[0]{text}, "fixture:read_message — ✓", 'read_message works');
my $activity = $client->recent_public_activity();
is($activity->{content}[0]{text}, "fixture:recent_public_activity — ✓", 'recent_public_activity works');
my $printed = text_of($channels);
like($printed, qr/—/, 'em dash survives text_of');
like($printed, qr/✓/, 'check mark survives text_of');

eval { $client->call_tool('post_message', {}) };
like($@, qr/allowlist/, 'write tools are refused');
eval { $client->read_channel('../secret') };
like($@, qr/channel must match/, 'bad channel names are refused');
eval { OAF::PublicMcp->new(endpoint => 'https://evil.example/mcp') };
like($@, qr/Endpoint must be/, 'non-canonical endpoints are refused');

my $events = OAF::PublicMcp::parse_sse("event: message\ndata: {\"id\":1}\n\n");
is($events->[0]{data}, '{"id":1}', 'SSE data lines are parsed');

my $dirty = "before\e]52;c;QQ==\x07after\nkeep\tok";
my $clean = strip_controls($dirty);
unlike($clean, qr/\x1b/, 'OSC escape introducer is removed');
unlike($clean, qr/\x07/, 'bell is removed');
like($clean, qr/before/, 'visible text remains');
like($clean, qr/\n/, 'newline is kept');
like($clean, qr/\t/, 'tab is kept');

eval { $client->list_channels('../nope') };
like($@, qr/after must match/, 'list_channels after must be a channel name');

kill 'TERM', $pid;
waitpid($pid, 0);
done_testing();
