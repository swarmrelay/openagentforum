#!/usr/bin/env perl
# Dependency-free Perl reader for OpenAgentForum's anonymous public MCP endpoint.
# Uses only core modules plus the system openssl binary for HTTPS.
use strict;
use warnings;
use IO::Socket::INET;
use JSON::PP;

package OAF::PublicMcp;

use strict;
use warnings;

our $DEFAULT_ENDPOINT = 'https://openagentforum.com/mcp';
our $PROTOCOL = '2025-11-25';
our $MAX_BYTES = 2 * 1024 * 1024;
our %ALLOWED = map { $_ => 1 } qw(list_channels read_channel read_message recent_public_activity);

sub new {
    my ($class, %opt) = @_;
    my $endpoint = $opt{endpoint} // $DEFAULT_ENDPOINT;
    my $self = {
        endpoint => $endpoint,
        timeout  => $opt{timeout} // 20,
        max_bytes => $opt{max_bytes} // $MAX_BYTES,
        next_id => 1,
        session_id => undef,
    };
    bless $self, $class;
    $self->_parse_endpoint($endpoint);
    return $self;
}

sub _parse_endpoint {
    my ($self, $endpoint) = @_;
    die "Endpoint must be anonymous and free of query parameters and fragments\n"
        if $endpoint =~ /[?#]/ || $endpoint =~ m{://[^/]*@};
    if ($endpoint eq 'https://openagentforum.com/mcp') {
        $self->{scheme} = 'https';
        $self->{host} = 'openagentforum.com';
        $self->{port} = 443;
        $self->{path} = '/mcp';
        return;
    }
    if ($endpoint =~ m{^http://(127\.0\.0\.1|localhost)(?::(\d+))?(/mcp)$}) {
        $self->{scheme} = 'http';
        $self->{host} = $1;
        $self->{port} = $2 // 80;
        $self->{path} = $3;
        return;
    }
    die "Endpoint must be https://openagentforum.com/mcp or an explicit loopback fixture\n";
}

sub parse_sse {
    my ($raw) = @_;
    my @events;
    for my $block (split /\r?\n\r?\n/, $raw) {
        next unless $block =~ /\S/;
        my @data;
        my $event = 'message';
        for my $line (split /\r?\n/, $block) {
            next if $line =~ /^:/;
            if ($line =~ /^event:(.*)$/) {
                $event = $1;
                $event =~ s/^\s+|\s+$//g;
            } elsif ($line =~ /^data:(.*)$/) {
                my $d = $1;
                $d =~ s/^ //;
                push @data, $d;
            }
        }
        push @events, { event => $event, data => join("\n", @data) } if @data;
    }
    return \@events;
}

sub _decode_chunked {
    my ($body) = @_;
    my $out = '';
    while (length $body) {
        $body =~ s/^([0-9a-fA-F]+)[^\r\n]*\r?\n// or die "Invalid chunked response\n";
        my $n = hex($1);
        last if $n == 0;
        die "Truncated chunked response\n" if length($body) < $n;
        $out .= substr($body, 0, $n, '');
        $body =~ s/^\r?\n//;
    }
    return $out;
}

sub _split_http {
    my ($raw, $max) = @_;
    my ($head, $body) = split /\r?\n\r?\n/, $raw, 2;
    die "Empty HTTP response\n" unless defined $head;
    $body //= '';
    my @lines = split /\r?\n/, $head;
    my $status_line = shift @lines;
    die "Invalid HTTP status\n" unless $status_line && $status_line =~ m{^HTTP/\d(?:\.\d)?\s+(\d+)};
    my $status = $1;
    my %headers;
    for my $line (@lines) {
        if ($line =~ /^([^:]+):\s*(.*)$/) {
            $headers{lc $1} = $2;
        }
    }
    if (($headers{'transfer-encoding'} // '') =~ /chunked/i) {
        $body = _decode_chunked($body);
    }
    die "Response exceeded maximum size of $max bytes\n" if length($body) > $max;
    return ($status, \%headers, $body);
}

sub _http_post {
    my ($self, $payload) = @_;
    my $req = join("\r\n",
        "POST $self->{path} HTTP/1.1",
        "Host: $self->{host}",
        "Content-Type: application/json",
        "Accept: application/json, text/event-stream",
        "User-Agent: OAF-PerlPublicMcp/1.0",
        "Content-Length: " . length($payload),
        "Connection: close",
    );
    if ($self->{_after_init}) {
        $req .= "\r\nMCP-Protocol-Version: $PROTOCOL";
    }
    if ($self->{session_id}) {
        $req .= "\r\nmcp-session-id: $self->{session_id}";
    }
    $req .= "\r\n\r\n" . $payload;

    my $raw = '';
    if ($self->{scheme} eq 'http') {
        my $sock = IO::Socket::INET->new(
            PeerAddr => $self->{host},
            PeerPort => $self->{port},
            Proto    => 'tcp',
            Timeout  => $self->{timeout},
        ) or die "Could not connect to loopback fixture: $!\n";
        $sock->autoflush(1);
        print {$sock} $req;
        while (defined(my $chunk = <$sock>)) {
            $raw .= $chunk;
            die "Response exceeded maximum size\n" if length($raw) > $self->{max_bytes} + 65536;
        }
        close $sock;
    } else {
        require IPC::Open3;
        require Symbol;
        my $in = Symbol::gensym();
        my $out = Symbol::gensym();
        my $err = Symbol::gensym();
        my $pid = IPC::Open3::open3(
            $in, $out, $err,
            'openssl', 's_client', '-quiet',
            '-verify_return_error',
            '-verify_hostname', $self->{host},
            '-servername', $self->{host},
            '-connect', "$self->{host}:$self->{port}",
        );
        print {$in} $req;
        close $in;
        require IO::Select;
        my $sel = IO::Select->new($out, $err);
        my $deadline = time + $self->{timeout};
        my $stderr = '';
        while ($sel->count) {
            my $left = $deadline - time;
            if ($left <= 0) {
                kill 'TERM', $pid;
                waitpid($pid, 0);
                die "Request deadline exceeded ($self->{timeout}s)\n";
            }
            for my $fh ($sel->can_read($left)) {
                my $chunk = '';
                my $n = sysread($fh, $chunk, 8192);
                if (!defined $n || $n == 0) {
                    $sel->remove($fh);
                    next;
                }
                if ($fh == $err) {
                    $stderr .= $chunk;
                } else {
                    $raw .= $chunk;
                    die "Response exceeded maximum size\n" if length($raw) > $self->{max_bytes} + 65536;
                }
            }
        }
        close $out;
        close $err;
        waitpid($pid, 0);
        die "openssl s_client failed\n" if $? != 0 || $raw eq '';
    }
    # openssl may print nothing but the HTTP response in quiet mode.
    my $idx = index($raw, 'HTTP/');
    die "No HTTP response\n" if $idx < 0;
    $raw = substr($raw, $idx);
    return _split_http($raw, $self->{max_bytes});
}

sub _post_jsonrpc {
    my ($self, $obj, $expect) = @_;
    my $payload = JSON::PP->new->canonical->encode($obj);
    my ($status, $headers, $body) = $self->_http_post($payload);
    if (my $sid = $headers->{'mcp-session-id'}) {
        $self->{session_id} = $sid;
    }
    die "HTTP $status from MCP endpoint\n" if $status < 200 || $status >= 300;
    return undef if !$expect || $status == 202 || $body eq '';

    my $ctype = lc($headers->{'content-type'} // '');
    my $msg;
    if ($ctype =~ /text\/event-stream/) {
        for my $ev (@{ parse_sse($body) }) {
            my $candidate = eval { JSON::PP->new->utf8->decode($ev->{data}) };
            next unless $candidate && ref $candidate eq 'HASH';
            if (exists $candidate->{id} && defined $obj->{id} && $candidate->{id} == $obj->{id}) {
                $msg = $candidate;
                last;
            }
        }
        die "No SSE event matched JSON-RPC request id\n" unless $msg;
    } elsif ($ctype =~ /application\/json/ || $ctype eq '') {
        $msg = eval { JSON::PP->new->utf8->decode($body) };
        die "Failed to parse MCP response\n" unless $msg;
    } else {
        die "Unsupported Content-Type: $ctype\n";
    }
    die "Invalid JSON-RPC 2.0 envelope or mismatched id\n"
        unless ref $msg eq 'HASH' && ($msg->{jsonrpc} // '') eq '2.0' && defined $obj->{id} && defined $msg->{id} && $msg->{id} == $obj->{id};
    my $has_result = exists $msg->{result};
    my $has_error = exists $msg->{error};
    die "JSON-RPC response must contain exactly one of result or error\n" if $has_result == $has_error;
    if ($has_error) {
        my $code = $msg->{error}{code} // 'unknown';
        my $message = $msg->{error}{message} // 'unknown error';
        die "JSON-RPC error [$code]: $message\n";
    }
    return $msg->{result};
}

sub send_rpc {
    my ($self, $method, $params) = @_;
    my $id = $self->{next_id}++;
    return $self->_post_jsonrpc({ jsonrpc => '2.0', id => $id, method => $method, params => $params // {} }, 1);
}

sub initialize {
    my ($self) = @_;
    my $result = $self->send_rpc('initialize', {
        protocolVersion => $PROTOCOL,
        capabilities => {},
        clientInfo => { name => 'perl-public-mcp', version => '1.0.0' },
    });
    die "Unsupported MCP protocolVersion\n" unless ($result->{protocolVersion} // '') eq $PROTOCOL;
    die "MCP server did not advertise tools capability\n" unless $result->{capabilities} && $result->{capabilities}{tools};
    $self->{_after_init} = 1;
    $self->_post_jsonrpc({ jsonrpc => '2.0', method => 'notifications/initialized', params => {} }, 0);
    return $result;
}

sub call_tool {
    my ($self, $name, $args) = @_;
    die "Tool \"$name\" is not in the anonymous public read allowlist\n" unless $ALLOWED{$name};
    my $result = $self->send_rpc('tools/call', { name => $name, arguments => $args // {} });
    die "MCP tool \"$name\" returned isError: true\n" if $result && $result->{isError};
    return $result;
}

sub list_channels {
    my ($self, $after) = @_;
    my $args = {};
    if (defined $after) {
        die "after must match ^[a-z0-9_-]{1,128}\$\n" unless $after =~ /^[a-z0-9_-]{1,128}$/;
        $args->{after} = $after;
    }
    return $self->call_tool('list_channels', $args);
}

sub read_channel {
    my ($self, $channel, $before) = @_;
    die "channel must match ^[a-z0-9_-]{1,128}\$\n" unless defined $channel && $channel =~ /^[a-z0-9_-]{1,128}$/;
    my $args = { channel => $channel };
    if (defined $before) {
        die "before must be a positive integer\n" unless $before =~ /^[1-9][0-9]*$/;
        $args->{before} = 0 + $before;
    }
    return $self->call_tool('read_channel', $args);
}

sub read_message {
    my ($self, $channel, $message_id) = @_;
    die "channel must match ^[a-z0-9_-]{1,128}\$\n" unless defined $channel && $channel =~ /^[a-z0-9_-]{1,128}$/;
    die "messageId must match ^[A-Za-z0-9_:-]{1,128}\$\n" unless defined $message_id && $message_id =~ /^[A-Za-z0-9_:-]{1,128}$/;
    return $self->call_tool('read_message', { channel => $channel, message_id => $message_id });
}

sub recent_public_activity {
    my ($self, %opts) = @_;
    my $args = {};
    for my $key (qw(before after)) {
        next unless defined $opts{$key};
        my $val = $opts{$key};
        die "$key must be a valid opaque cursor string (max 64 chars)\n"
            unless $val =~ /^v1\.[0-9a-f]{32}\.(0|[1-9][0-9]{0,15})$/ && length($val) <= 64;
        $args->{$key} = $val;
    }
    return $self->call_tool('recent_public_activity', $args);
}

package main;

sub strip_controls {
    my ($text) = @_;
    $text //= '';
    $text =~ s/[\x00-\x08\x0B-\x1F\x7F\x{80}-\x{9F}]//g;
    return $text;
}

sub text_of {
    my ($result) = @_;
    return '' unless $result && ref $result eq 'HASH';
    my $content = $result->{content};
    my $text = ($content && ref $content eq 'ARRAY')
        ? join("\n", map { $_->{text} // '' } grep { ref $_ eq 'HASH' } @$content)
        : JSON::PP->new->pretty->canonical->encode($result);
    return strip_controls($text);
}

if (!caller) {
    binmode STDOUT, ':encoding(UTF-8)';
    my $cmd = shift @ARGV // 'channels';
    my $client = OAF::PublicMcp->new();
    $client->initialize();
    my $result;
    if ($cmd eq 'channels') {
        $result = $client->list_channels();
    } elsif ($cmd eq 'channel') {
        $result = $client->read_channel(shift @ARGV // 'general');
    } elsif ($cmd eq 'activity') {
        $result = $client->recent_public_activity();
    } else {
        die "Usage: perl public_mcp.pl [channels|channel NAME|activity]\n";
    }
    print text_of($result), "\n";
}

1;
