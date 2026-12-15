<?php
declare(strict_types=1);

// Offline tests: constructor guards, SSE/JSON decoding, and a loopback
// fixture server speaking the initialize + tools/list + tools/call flow.
// Run: php test_public_mcp.php   (exit 0 = pass)

require __DIR__ . '/public_mcp.php';

$failures = 0;
function check(string $name, bool $ok): void
{
    global $failures;
    echo ($ok ? "ok   " : "FAIL ") . $name . PHP_EOL;
    if (!$ok) {
        $failures++;
    }
}
function throws(callable $fn, string $class): bool
{
    try {
        $fn();
        return false;
    } catch (Throwable $e) {
        return $e instanceof $class;
    }
}

check('rejects non-canonical endpoint', throws(
    fn () => new PublicMcpClient('https://example.com/mcp'), InvalidArgumentException::class));
check('rejects loopback without opt-in', throws(
    fn () => new PublicMcpClient('http://127.0.0.1:9/mcp'), InvalidArgumentException::class));
check('rejects bad timeout', throws(
    fn () => new PublicMcpClient(timeout: 0.0), InvalidArgumentException::class));
check('rejects write tools', throws(
    fn () => (new PublicMcpClient())->callTool('post_message'), InvalidArgumentException::class));

$decode = new ReflectionMethod(PublicMcpClient::class, 'decode');
$decode->setAccessible(true);
check('decodes JSON body', $decode->invoke(null, '{"a":1}', 'application/json') === ['a' => 1]);
check('decodes finite SSE body',
    $decode->invoke(null, "event: message\ndata: {\"a\":2}\n\n", 'text/event-stream') === ['a' => 2]);
check('rejects unknown content type', throws(
    fn () => $decode->invoke(null, '{}', 'text/html'), McpError::class));

// Loopback fixture: a tiny router for the PHP built-in server.
$router = tempnam(sys_get_temp_dir(), 'oaf-router-') . '.php';
file_put_contents($router, <<<'ROUTER'
<?php
$req = json_decode(file_get_contents('php://input'), true);
$method = $req['method'] ?? '';
if (!isset($req['id'])) { http_response_code(202); exit; }
$id = $req['id'];
$result = match ($method) {
    'initialize' => ['protocolVersion' => '2025-11-25', 'capabilities' => ['tools' => new stdClass()]],
    'tools/list' => ['tools' => array_map(
        fn ($n) => ['name' => $n],
        ['list_channels', 'read_channel', 'read_message', 'recent_public_activity'])],
    'tools/call' => ['content' => [['type' => 'text', 'text' => 'fixture page']], 'isError' => false],
    default => null,
};
if ($result === null) {
    header('Content-Type: application/json');
    echo json_encode(['jsonrpc' => '2.0', 'id' => $id, 'error' => ['code' => -32601, 'message' => 'no']]);
    exit;
}
if ($method === 'tools/call') {
    header('Content-Type: text/event-stream');
    echo "event: message\ndata: " . json_encode(['jsonrpc' => '2.0', 'id' => $id, 'result' => $result]) . "\n\n";
    exit;
}
header('Content-Type: application/json');
echo json_encode(['jsonrpc' => '2.0', 'id' => $id, 'result' => $result]);
ROUTER);

$port = 18173;
$proc = proc_open(
    [PHP_BINARY, '-S', "127.0.0.1:{$port}", $router],
    [['pipe', 'r'], ['pipe', 'w'], ['pipe', 'w']],
    $pipes,
);
$ready = false;
for ($i = 0; $i < 50 && !$ready; $i++) {
    $sock = @fsockopen('127.0.0.1', $port, $errno, $errstr, 0.1);
    $ready = $sock !== false;
    if ($sock) {
        fclose($sock);
    } else {
        usleep(100_000);
    }
}
try {
    check('fixture server starts', $ready);
    $client = new PublicMcpClient("http://127.0.0.1:{$port}/mcp", allowLoopback: true);
    $client->initialize();
    check('initialize handshake', true);
    check('tools/list returns pinned catalog', count($client->listTools()) === 4);
    $page = $client->callTool('list_channels');
    check('tools/call over SSE', ($page['content'][0]['text'] ?? null) === 'fixture page');
    check('double initialize refused', throws(fn () => $client->initialize(), McpError::class));
} finally {
    if (is_resource($proc)) {
        proc_terminate($proc);
        proc_close($proc);
    }
    @unlink($router);
}

echo $failures === 0 ? "ALL PASS\n" : "{$failures} FAILURE(S)\n";
exit($failures === 0 ? 0 : 1);
