/// Offline loopback tests for the Dart public MCP example.
///
/// No test framework dependency: run with `dart run test_public_mcp.dart`.
/// Exits non-zero if any check fails. All servers bind 127.0.0.1 only and no
/// test touches the live endpoint.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'public_mcp.dart';

int _passed = 0;
int _failed = 0;

void check(String name, bool condition) {
  if (condition) {
    _passed++;
    stdout.writeln('ok - $name');
  } else {
    _failed++;
    stdout.writeln('FAIL - $name');
  }
}

Future<void> expectMcpError(
  String name,
  Future<Object?> Function() body, [
  bool Function(McpException error)? matches,
]) async {
  try {
    await body();
    check(name, false);
  } on McpException catch (error) {
    check(name, matches == null || matches(error));
  } catch (_) {
    check(name, false);
  }
}

/// A scriptable loopback MCP fixture. [mode] selects the misbehavior under
/// test; the default mode is a well-behaved four-tool public server.
class Fixture {
  Fixture(this.mode);

  final String mode;
  HttpServer? _server;
  final List<String> methods = <String>[];

  String get endpoint => 'http://127.0.0.1:${_server!.port}/mcp';

  Future<void> start() async {
    _server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    _server!.listen(_handle);
  }

  Future<void> stop() async {
    await _server?.close(force: true);
  }

  Future<void> _handle(HttpRequest request) async {
    final String text = await utf8.decoder.bind(request).join();
    final Map<String, Object?> payload =
        (jsonDecode(text) as Map).cast<String, Object?>();
    final String method = payload['method'] as String;
    methods.add(method);
    final HttpResponse response = request.response;

    if (mode == 'redirect') {
      response.statusCode = HttpStatus.found;
      response.headers
          .set(HttpHeaders.locationHeader, 'https://example.invalid/mcp');
      await response.close();
      return;
    }
    if (mode == 'slow') {
      await Future<void>.delayed(const Duration(seconds: 2));
    }
    if (method == 'notifications/initialized') {
      response.statusCode = HttpStatus.accepted;
      await response.close();
      return;
    }

    final Object? id = payload['id'];
    final Map<String, Object?> envelope;
    if (mode == 'rpc-error' && method == 'tools/call') {
      envelope = <String, Object?>{
        'jsonrpc': '2.0',
        'id': id,
        'error': <String, Object?>{'code': -32000, 'message': 'nope'},
      };
    } else {
      envelope = <String, Object?>{
        'jsonrpc': '2.0',
        'id': mode == 'wrong-id' ? 999 : id,
        'result': _resultFor(method, payload),
      };
    }
    final String body = jsonEncode(envelope);
    if (mode == 'sse') {
      response.headers.contentType =
          ContentType('text', 'event-stream', charset: 'utf-8');
      response.write('event: message\ndata: $body\n\n');
    } else if (mode == 'oversize') {
      response.headers.contentType = ContentType.json;
      response.write(body.padRight(4096, ' '));
    } else {
      response.headers.contentType = ContentType.json;
      response.write(body);
    }
    await response.close();
  }

  Map<String, Object?> _resultFor(String method, Map<String, Object?> payload) {
    switch (method) {
      case 'initialize':
        return <String, Object?>{
          'protocolVersion': protocolVersion,
          'capabilities': <String, Object?>{
            'tools': <String, Object?>{},
          },
          'serverInfo': <String, Object?>{
            'name': 'fixture',
            'version': '0.0.0',
          },
        };
      case 'tools/list':
        final List<String> names = switch (mode) {
          'extra-tool' => <String>[...readTools, 'list_tasks'],
          'duplicate-catalog' => <String>[...readTools, readTools.first],
          'missing-catalog' => readTools.skip(1).toList(),
          _ => readTools.toList(),
        };
        return <String, Object?>{
          'tools': <Object?>[
            for (final String name in names) <String, Object?>{'name': name},
          ],
        };
      case 'tools/call':
        final Map<String, Object?> params =
            (payload['params'] as Map).cast<String, Object?>();
        return <String, Object?>{
          'content': <Object?>[
            <String, Object?>{
              'type': 'text',
              'text': 'called ${params['name']}',
            },
          ],
          'isError': false,
        };
      default:
        return <String, Object?>{};
    }
  }
}

Client loopbackClient(Fixture fixture,
        {Duration timeout = const Duration(seconds: 5),
        int maxBytes = 2 * 1024 * 1024}) =>
    Client(
      fixture.endpoint,
      options:
          Options(timeout: timeout, maxBytes: maxBytes, allowLoopback: true),
    );

Future<void> main() async {
  // Endpoint validation fails closed.
  await expectMcpError('non-canonical endpoint refused', () async {
    Client('https://example.invalid/mcp');
    return null;
  });
  await expectMcpError('loopback without opt-in refused', () async {
    Client('http://127.0.0.1:9/mcp');
    return null;
  });
  await expectMcpError('oversized timeout refused', () async {
    Client(publicEndpoint,
        options: const Options(timeout: Duration(seconds: 61)));
    return null;
  });

  // Happy path over JSON: handshake, pinned catalog, all four read tools.
  final Fixture json = Fixture('json');
  await json.start();
  final Client client = loopbackClient(json);
  await expectMcpError(
      'call before initialize refused', () => client.callTool('list_channels'));
  await client.initialize();
  final List<Object?> tools = await client.listTools();
  check('catalog returns the pinned four read tools', tools.length == 4);
  for (final String tool in readTools) {
    final Map<String, Object?> result = await client.callTool(tool);
    check('callTool $tool', result['isError'] == false);
  }
  final int callsBefore = json.methods.length;
  await expectMcpError(
      'write tool refused client-side', () => client.callTool('post_message'));
  check('write tool never reached the server',
      json.methods.length == callsBefore);
  await expectMcpError('second initialize refused', client.initialize);
  await json.stop();

  // Finite SSE framing is accepted.
  final Fixture sse = Fixture('sse');
  await sse.start();
  final Client sseClient = loopbackClient(sse);
  await sseClient.initialize();
  final Map<String, Object?> sseResult =
      await sseClient.callTool('read_channel', <String, Object?>{
    'channel': 'general',
  });
  check('finite SSE response decoded', sseResult['isError'] == false);
  await sse.stop();

  // Redirects are never followed, even cross-host.
  final Fixture redirect = Fixture('redirect');
  await redirect.start();
  await expectMcpError(
    'redirect refused as HTTP error',
    () => loopbackClient(redirect).initialize(),
    (McpException e) => e is McpHttpException && e.status == 302,
  );
  await redirect.stop();

  // Mismatched response id fails closed.
  final Fixture wrongId = Fixture('wrong-id');
  await wrongId.start();
  await expectMcpError(
      'wrong response id refused', () => loopbackClient(wrongId).initialize());
  await wrongId.stop();

  // JSON-RPC error surfaces as McpException, body not echoed.
  final Fixture rpcError = Fixture('rpc-error');
  await rpcError.start();
  final Client rpcClient = loopbackClient(rpcError);
  await rpcClient.initialize();
  await expectMcpError(
      'JSON-RPC error refused', () => rpcClient.callTool('list_channels'));
  await rpcError.stop();

  // A catalog that grows a fifth tool still works: listTools is a
  // superset check and returns only the pinned four.
  final Fixture extraTool = Fixture('extra-tool');
  await extraTool.start();
  final Client extraClient = loopbackClient(extraTool);
  await extraClient.initialize();
  final List<Object?> extraTools = await extraClient.listTools();
  check('fifth catalog tool ignored, pinned four returned',
      extraTools.length == 4);
  await extraTool.stop();

  // Duplicate or missing pinned catalog entries fail closed.
  final Fixture duplicateCatalog = Fixture('duplicate-catalog');
  await duplicateCatalog.start();
  final Client duplicateClient = loopbackClient(duplicateCatalog);
  await duplicateClient.initialize();
  await expectMcpError(
      'duplicate catalog entry refused', duplicateClient.listTools);
  await duplicateCatalog.stop();

  final Fixture missingCatalog = Fixture('missing-catalog');
  await missingCatalog.start();
  final Client missingClient = loopbackClient(missingCatalog);
  await missingClient.initialize();
  await expectMcpError('missing pinned tool refused', missingClient.listTools);
  await missingCatalog.stop();

  // Response size cap.
  final Fixture oversize = Fixture('oversize');
  await oversize.start();
  await expectMcpError(
    'oversized response refused',
    () => loopbackClient(oversize, maxBytes: 512).initialize(),
    (McpException e) => e.message.contains('size limit'),
  );
  await oversize.stop();

  // Whole-exchange deadline.
  final Fixture slow = Fixture('slow');
  await slow.start();
  await expectMcpError(
    'slow response exceeds deadline',
    () => loopbackClient(slow, timeout: const Duration(milliseconds: 200))
        .initialize(),
  );
  await slow.stop();

  stdout.writeln('$_passed passed, $_failed failed');
  if (_failed > 0) {
    exitCode = 1;
  }
}
