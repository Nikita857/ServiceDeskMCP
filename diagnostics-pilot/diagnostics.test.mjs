import { test } from 'node:test';
import { createHmac, randomUUID } from 'node:crypto';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { once } from 'node:events';
import { buildNodeCall, createApprovalVerifier, handleMcpRequest, readNodeResult } from './protocol.mjs';

test('the gateway request carries a fixed node, MCP server and argument-free tool', () => {
    const args = buildNodeCall('a'.repeat(64), 'windows_version');
    assert.equal(args[args.indexOf('--node') + 1], 'a'.repeat(64));
    assert.equal(args[args.indexOf('--command') + 1], 'mcp.tools.call.v1');
    assert.deepEqual(JSON.parse(args[args.indexOf('--params') + 1]), {
        server: 'servicedesk-diagnostics', tool: 'windows_version', arguments: {},
    });
    assert.throws(() => buildNodeCall('a'.repeat(64), 'system.run'));
    assert.throws(() => buildNodeCall('--all', 'windows_version'));
});

test('the HTTP bridge rejects unauthorized and unknown calls and forwards a fixed diagnostic', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'sd-diagnostics-test-'));
    const key = 'synthetic-key-for-tests-only-123456789';
    let bridge;
    try {
        // The test CLI is passed the real argv shape by the bridge, without opening a Gateway connection.
        await writeFile(join(directory, 'nodes'), `
            const assert = require('node:assert/strict');
            const args = process.argv.slice(2);
            assert.equal(process.env.SD_DIAGNOSTICS_BRIDGE_KEY, undefined);
            assert.equal(args[0], 'invoke');
            assert.equal(args[args.indexOf('--node') + 1], '${'a'.repeat(64)}');
            assert.equal(args[args.indexOf('--command') + 1], 'mcp.tools.call.v1');
            const request = JSON.parse(args[args.indexOf('--params') + 1]);
            if (request.tool === 'desktop_operation_catalog') {
                assert.deepEqual(request.arguments, {});
                console.log(JSON.stringify({payload: {content: [{type: 'text', text: '[]'}]}}));
            } else if (request.tool === 'desktop_operation_run') {
                assert.deepEqual(request.arguments, {id: 'future_tool', version: 1, fingerprint: 'example', parameters: {}});
                console.log(JSON.stringify({payload: {content: [{type: 'text', text: '{"operation":"future_tool","output":"ok"}'}]}}));
            } else {
                assert.deepEqual(request, {
                    server: 'servicedesk-diagnostics', tool: 'windows_version', arguments: {},
                });
                console.log(JSON.stringify({ payload: { content: [{ type: 'text', text: '10.0.22631' }] } }));
            }
        `);
        bridge = spawn(process.execPath, [fileURLToPath(new URL('./gateway-bridge.mjs', import.meta.url))], {
            cwd: directory,
            env: { ...process.env, SD_DIAGNOSTICS_BRIDGE_KEY: key, SD_DIAGNOSTICS_NODE_ID: 'a'.repeat(64),
                SD_DIAGNOSTICS_OPENCLAW_BIN: process.execPath, SD_DIAGNOSTICS_BIND: '127.0.0.1', SD_DIAGNOSTICS_PORT: '0' },
        });
        const [listening] = await once(bridge.stdout, 'data', { signal: AbortSignal.timeout(5000) });
        const port = /:(\d+)/.exec(listening.toString())[1];
        const call = (name, token, nodeId = 'a'.repeat(64), body) => fetch(`http://127.0.0.1:${port}/diagnostics/${name}`, {
            method: 'POST', headers: { authorization: `Bearer ${token}`, 'x-diagnostics-node-id': nodeId },
            signal: AbortSignal.timeout(5000),
            body,
        });
        assert.equal((await call('windows_version', 'wrong')).status, 401);
        assert.equal((await call('exec', key)).status, 404);
        assert.equal((await call('windows_version', key, 'b'.repeat(64))).status, 409);
        const response = await call('windows_version', key);
        assert.equal(response.status, 200);
        assert.deepEqual(await response.json(), { operation: 'windows_version', output: '10.0.22631' });
        assert.deepEqual(await (await call('catalog', key)).json(), []);
        assert.equal((await call('run', key, undefined, 'invalid')).status, 400);
        const run = await call('run', key, undefined, JSON.stringify({
            id: 'future_tool', version: 1, fingerprint: 'example', parameters: {},
        }));
        assert.equal(run.status, 200);
        assert.deepEqual(await run.json(), { operation: 'future_tool', output: 'ok' });
    } finally {
        if (bridge && bridge.exitCode === null) {
            const exited = once(bridge, 'exit');
            bridge.kill();
            await exited;
        }
        await rm(directory, { recursive: true, force: true });
    }
});

test('the Windows node accepts only fixed checks with no runtime arguments', async () => {
    const calls = [];
    const run = async (operation) => { calls.push(operation); return '10.0.22631'; };
    const request = (name, args) => ({ jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name, arguments: args } });
    const rejected = await handleMcpRequest(request('windows_version', { command: 'whoami' }), run);
    assert.equal(rejected.error.code, -32602);
    assert.ok((await handleMcpRequest(request('exec', {}), run)).error);
    const accepted = await handleMcpRequest(request('windows_version', {}), run);
    assert.deepEqual(calls, ['windows_version']);
    assert.deepEqual(readNodeResult(JSON.stringify({ payload: accepted.result }), 'windows_version'), {
        operation: 'windows_version', output: '10.0.22631',
    });
    assert.throws(() => readNodeResult(JSON.stringify({ payload: { isError: true, content: [] } }), 'windows_version'));
});

test('OpenClaw bridge mode makes desktop tools available to direct node invocation', async () => {
    const listed = await handleMcpRequest({ id: 1, method: 'tools/list' }, undefined, undefined, {
        openClawBridge: true,
    });
    const tools = Object.fromEntries(listed.result.tools.map((tool) => [tool.name, tool]));
    assert.equal(tools.desktop_operation_catalog._meta?.ui?.visibility, undefined);
    assert.equal(tools.desktop_operation_run._meta?.ui?.visibility, undefined);
    assert.equal(tools.restart_print_spooler, undefined);
});

test('the print spooler exposes a read-only status and a fixed restart action', async () => {
    const listed = await handleMcpRequest({ id: 1, method: 'tools/list' });
    const tools = Object.fromEntries(listed.result.tools.map((tool) => [tool.name, tool]));
    assert.equal(tools.print_spooler_status.annotations.readOnlyHint, true);
    assert.equal(tools.restart_print_spooler, undefined);
    assert.deepEqual(tools.desktop_operation_run._meta.ui.visibility, ['app']);
    const request = (arguments_) => ({
        id: 2, method: 'tools/call', params: { name: 'restart_print_spooler', arguments: arguments_ },
    });
    const calls = [];
    const run = async (name) => { calls.push(name); return 'Spooler=Running'; };
    assert.equal((await handleMcpRequest(request({ service: 'Other' }), run)).error.code, -32602);
    assert.deepEqual(calls, []);
    assert.ok((await handleMcpRequest(request({}), run)).error);
    const key = 'test-only-desktop-approval-key-123456';
    const verifier = createApprovalVerifier(key);
    const requestTool = (name, args) => handleMcpRequest({
        id: 2, method: 'tools/call', params: { name, arguments: args },
    }, run, verifier, { openClawBridge: true });
    const catalog = await requestTool('desktop_operation_catalog', {});
    const descriptor = JSON.parse(catalog.result.content[0].text).find(({ id }) => id === 'restart_print_spooler');
    const { id, version, fingerprint, approvalChallenge } = descriptor;
    const operation = { id, version, fingerprint, parameters: {} };
    assert.ok((await requestTool('desktop_operation_run', operation)).error);
    const nonce = randomUUID();
    const expires = Date.now() + 30000;
    const signature = createHmac('sha256', key)
        .update([approvalChallenge, id, version, fingerprint, nonce, expires].join('.')).digest('hex');
    const approved = { ...operation, grant: { nonce, expires, signature } };
    assert.ok((await requestTool('desktop_operation_run', { ...approved, parameters: { service: 'Another' } })).error);
    const accepted = await requestTool('desktop_operation_run', approved);
    assert.ok((await requestTool('desktop_operation_run', approved)).error);
    assert.ok((await handleMcpRequest({
        id: 2, method: 'tools/call', params: { name: 'desktop_operation_run', arguments: approved },
    }, run, createApprovalVerifier(key))).error);
    assert.deepEqual(calls, ['restart_print_spooler']);
    assert.deepEqual(JSON.parse(accepted.result.content[0].text),
        { operation: 'restart_print_spooler', output: 'Spooler=Running' });
});

test('the desktop catalog returns versioned descriptors and the dispatcher pins the fingerprint', async () => {
    const call = (name, args, run) => handleMcpRequest({
        id: 3, method: 'tools/call', params: { name, arguments: args },
    }, run);
    const catalog = await call('desktop_operation_catalog', {}, () => assert.fail('Catalog must not run a script'));
    const descriptor = JSON.parse(catalog.result.content[0].text).find((entry) => entry.id === 'windows_version');
    assert.equal(descriptor.version, 1);
    assert.match(descriptor.fingerprint, /^[a-f0-9]{64}$/);
    assert.equal(descriptor.changesState, false);
    const request = { id: descriptor.id, version: descriptor.version, fingerprint: descriptor.fingerprint, parameters: {} };
    const runs = [];
    const run = async (name) => { runs.push(name); return '10.0.22631'; };
    assert.ok((await call('desktop_operation_run', { ...request, fingerprint: '0'.repeat(64) }, run)).error);
    assert.ok((await call('desktop_operation_run', { ...request, parameters: { script: 'Get-Date' } }, run)).error);
    const accepted = await call('desktop_operation_run', request, run);
    assert.deepEqual(JSON.parse(accepted.result.content[0].text), { operation: 'windows_version', output: '10.0.22631' });
    assert.deepEqual(runs, ['windows_version']);
});
