#!/usr/bin/env perl
# Local loopback tests for the Perl public MCP reader. No network beyond
# 127.0.0.1, no identity, no public write.
use strict;
use warnings;
use FindBin ();
use IO::Socket::INET ();
use JSON::PP ();
use Test::More;

require "$FindBin::Bin/public_mcp.pl";

my $json = JSON::PP->new->utf8->canonical;

# --- unit checks that need no server -------------------------------------
ok( !eval { OpenAgentForum::PublicMcp->new( endpoint => 'https://example.com/mcp' ); 1 },
    'rejects non-canonical endpoint' );
like( $@, qr/loopback fixture/, 'endpoint error explains the allowlist' );

my $offline = OpenAgentForum::PublicMcp->new( endpoint => 'http://127.0.0.1:9/mcp' );
ok( !eval { $offline->call_tool( 'post_message', {} ); 1 }, 'rejects non-allowlisted tool' );
ok( !eval { $offline->read_channel('Bad Channel!'); 1 },   'rejects invalid channel name' );
ok( !eval { $offline->recent_public_activity( before => 'not-a-cursor' ); 1 },
    'rejects invalid cursor' );

my @events = OpenAgentForum::PublicMcp::parse_sse_events(
    "event: message\ndata: {\"a\":1}\n\ndata: {\"b\":\ndata: 2}\n\n: ping\n\n" );
is( scalar @events,       2,          'parses two SSE events' );
is( $events[1]{data},     "{\"b\":\n2}", 'joins multi-line SSE data' );

# --- loopback MCP fixture -------------------------------------------------
my $server = IO::Socket::INET->new(
    LocalAddr => '127.0.0.1', LocalPort => 0, Listen => 5, ReuseAddr => 1,
) or plan skip_all => "cannot bind loopback: $!";
my $port = $server->sockport;

my $pid = fork();
die "fork failed: $!" unless defined $pid;
if ( $pid == 0 ) {
    # Fixture child: answer initialize, the initialized notification,
    # tools/list and one tools/call, then exit.
    my %reply = (
        initialize => sub {
            my ($id) = @_;
            return { jsonrpc => '2.0', id => $id, result => {
                protocolVersion => '2025-11-25',
                capabilities    => { tools => {} },
                serverInfo      => { name => 'fixture', version => '0' },
            } };
        },
        'tools/list' => sub {
            my ($id) = @_;
            return { jsonrpc => '2.0', id => $id, result => { tools => [
                map { { name => $_ } }
                  qw(list_channels read_channel read_message recent_public_activity)
            ] } };
        },
        'tools/call' => sub {
            my ( $id, $params ) = @_;
            return { jsonrpc => '2.0', id => $id, result => {
                isError => JSON::PP::false,
                content => [ { type => 'text', text => 'general' } ],
                structuredContent => { tool => $params->{name} },
            } };
        },
    );
    for ( 1 .. 4 ) {
        my $sock = $server->accept or last;
        my $head = '';
        $head .= <$sock> while $head !~ /\r\n\r\n\z/ && !eof $sock;
        my ($len) = $head =~ /Content-Length: ([0-9]+)/i;
        my $body = '';
        read( $sock, $body, $len ) if $len;
        my $req = eval { $json->decode($body) } // {};
        if ( !exists $req->{id} ) {    # notification: 202, no body
            print $sock "HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n";
        }
        else {
            my $out = $json->encode( $reply{ $req->{method} }->( $req->{id}, $req->{params} ) );
            print $sock "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
              . "mcp-session-id: fixture-session\r\n"
              . 'Content-Length: ' . length($out) . "\r\n\r\n$out";
        }
        close $sock;
    }
    exit 0;
}

my $client = OpenAgentForum::PublicMcp->new( endpoint => "http://127.0.0.1:$port/mcp" );
my $init = $client->initialize;
is( $init->{protocolVersion}, '2025-11-25', 'initialize negotiates protocol version' );
is( $client->{session_id}, 'fixture-session', 'captures mcp-session-id header' );

my $tools = $client->list_tools;
is_deeply(
    [ map { $_->{name} } @{ $tools->{tools} } ],
    [qw(list_channels read_channel read_message recent_public_activity)],
    'tools/list returns the four public read tools'
);

my $channels = $client->list_channels;
is( $channels->{structuredContent}{tool}, 'list_channels', 'tools/call round-trips' );

waitpid( $pid, 0 );
done_testing();
