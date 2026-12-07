import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { createTaskRelay, readTaskEvent } from './openclaw-task.mjs';

test('only events for the exact delegated session and run become chat output', () => {
    const run = { sessionKey: 'agent:printer:servicedesk-42', runId: 'run-42', nodeId: 'a'.repeat(64) };
    const payload = { sessionKey: run.sessionKey, runId: run.runId, data: { phase: 'start', name: 'printer_status' } };
    assert.equal(readTaskEvent({ event: 'session.tool', payload: { ...payload, runId: 'other' } }, run), undefined);
    assert.deepEqual(readTaskEvent({ event: 'session.tool', payload }, run),
        { kind: 'progress', text: 'Начинаю проверку.' });
});

test('Windows exec progress displays the complete command and keeps embedded backticks in the code block', () => {
    const run = { sessionKey: 'agent:support:servicedesk-42', runId: 'run-42', nodeId: 'a'.repeat(64) };
    const event = (command) => readTaskEvent({
        event: 'session.tool',
        payload: { ...run, data: { phase: 'start', name: 'exec', args: { command } } },
    }, run);

    assert.equal(event('C:\\Windows\\System32\\tzutil.exe /g').text,
        'Запрашиваю выполнение команды на вашем ПК.\n\n```powershell\nC:\\Windows\\System32\\tzutil.exe /g\n```');
    assert.equal(event('Get-Service -Name Spooler | Select-Object Status').text,
        'Запрашиваю выполнение команды на вашем ПК.\n\n```powershell\nGet-Service -Name Spooler | Select-Object Status\n```');
    assert.equal(event('Write-Output "```"').text,
        'Запрашиваю выполнение команды на вашем ПК.\n\n````powershell\nWrite-Output "```"\n````');
});

test('Windows exec progress distinguishes waiting, rejection and completion', () => {
    const run = { sessionKey: 'agent:support:servicedesk-42', runId: 'run-42' };
    const event = (status, isError = false) => readTaskEvent({
        event: 'agent',
        payload: { ...run, stream: 'tool', data: { phase: 'result', name: 'exec', isError,
            result: { details: { status } } } },
    }, run);

    assert.equal(event('approval-pending').text, 'Жду подтверждения для выполнения команды.');
    assert.equal(event('running').text, 'Выполняю команду.');
    assert.equal(event('denied').text, 'Запуск команды отклонён. Проверку остановил.');
    assert.equal(event('failed', true).text, 'При выполнении команды возникла ошибка.');
    assert.equal(event('completed').text, 'Выполнил команду.');
    assert.equal(event(undefined).text, 'Получил результат команды.');
});

test('an interpreter rejected before approval stops the run and suppresses retries', async () => {
    const nodeId = 'a'.repeat(64);
    const calls = [];
    let emit;
    let acknowledgeAbort;
    const relay = createTaskRelay({ port: 9002, token: 'test', agentId: 'support', nodeId }, ({ onEvent }) => {
        emit = onEvent;
        return {
            connection: Promise.resolve(),
            async request(method, params) {
                calls.push({ method, params });
                if (method === 'node.list') return { nodes: [{ nodeId, connected: true }] };
                if (method === 'chat.send') return { runId: 'run-42' };
                if (method === 'chat.abort') return new Promise(resolve => { acknowledgeAbort = resolve; });
                return {};
            },
            close() {},
        };
    });
    const messages = [];
    const response = Object.assign(new EventEmitter(), {
        writeHead() {}, flushHeaders() {}, write(line) { messages.push(JSON.parse(line)); },
        end() { this.writableEnded = true; },
    });
    await relay.start({ id: 'request', question: 'Проверь часовой пояс', guidance: '' }, response);
    const sessionKey = 'agent:support:servicedesk-request';
    const prompt = JSON.parse(calls.find(call => call.method === 'chat.send').params.message);
    const payload = { sessionKey, runId: 'run-42', data: { phase: 'result', name: 'exec', toolCallId: 'failed',
        result: { content: [{ type: 'text', text: JSON.stringify({ status: 'error', tool: 'exec',
            error: 'SYSTEM_RUN_DENIED: approval cannot safely bind this interpreter/runtime command\nNo approval request was created for this attempt;' }) }] } } };
    emit({ event: 'session.tool', payload });
    emit({ event: 'session.tool', payload: { ...payload, data: { ...payload.data, phase: 'start',
        toolCallId: 'retry', args: { command: 'ls -la /tmp' } } } });
    assert.deepEqual(calls.at(-1), { method: 'chat.abort', params: { sessionKey, runId: 'run-42' } });
    assert.match(prompt.purpose, /do not inspect.*workspace/i);
    acknowledgeAbort();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(response.writableEnded, true);
    assert.deepEqual(messages, [{ kind: 'completed',
        text: 'Не удалось запустить команду на вашем ПК. Запрос на подтверждение не был создан, проверку остановил.' }]);
});

test('the relay subscribes before submitting and only accepts decisions for this request', async () => {
    const nodeId = 'a'.repeat(64);
    const calls = [];
    let emit;
    let pendingApprovals = [];
    const connect = ({ onEvent }) => {
        emit = onEvent;
        return {
            connection: Promise.resolve(),
            async request(method, params) {
                calls.push({ method, params });
                if (method === 'node.list') return { nodes: [{ nodeId, connected: true }] };
                if (method === 'chat.send') return { runId: 'actual-run' };
                if (method === 'exec.approval.list') return pendingApprovals;
                return {};
            },
            close() {},
        };
    };
    const relay = createTaskRelay({ port: 9002, token: 'test', agentId: 'printer', nodeId }, connect);
    const messages = [];
    const response = Object.assign(new EventEmitter(), {
        writeHead() {}, flushHeaders() {}, write(line) { messages.push(JSON.parse(line)); },
        end() { this.writableEnded = true; },
    });
    await relay.start({ id: 'request', question: 'Не печатает', guidance: 'Инструкция' }, response);
    const sessionKey = 'agent:printer:servicedesk-request';
    assert.deepEqual(calls.map(call => call.method), ['node.list', 'sessions.messages.subscribe', 'chat.send']);
    assert.deepEqual(calls[1].params, { key: sessionKey, includeApprovals: true, includeLiveToolOutput: true });
    const message = JSON.parse(calls[2].params.message);
    assert.equal(message.userRequest, 'Не печатает');
    assert.equal(message.knowledgeBaseReference, 'Инструкция');
    assert.equal(message.targetNodeId, nodeId);
    assert.match(message.purpose, /not execution permission/);
    assert.doesNotMatch(message.purpose, /print|spooler/i);
    assert.equal(await relay.decide({ id: 'request', approvalId: 'foreign', approved: true }), false);
    const toolCall = { type: 'toolCall', id: 'exec-1', name: 'exec', arguments: { command: 'Get-TimeZone' } };
    emit({ event: 'session.tool', payload: { sessionKey, runId: 'actual-run',
        data: { phase: 'start', name: 'exec', toolCallId: toolCall.id } } });
    emit({ event: 'session.message', payload: { sessionKey, runId: 'actual-run',
        message: { role: 'assistant', content: [toolCall] } } });
    const approval = { event: 'exec.approval.requested', payload: { id: 'allowed', request: {
        sessionKey, runId: 'actual-run', nodeId, host: 'node',
        systemRunPlan: { argv: ['C:\\Windows\\System32\\tzutil.exe', '/g'] },
    } } };
    pendingApprovals = [approval.payload];
    const projected = { phase: 'pending', sessionKey, approval: { id: 'allowed',
        presentation: { kind: 'exec', host: 'node', nodeId } } };
    emit({ event: 'session.approval', payload: { ...projected, sourceSessionKey: 'other' } });
    assert.equal(calls.some(call => call.method === 'exec.approval.list'), false);
    emit({ event: 'session.approval', payload: projected });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(calls.at(-1).method, 'exec.approval.list');
    assert.equal(await relay.decide({ id: 'request', approvalId: 'allowed', approved: true }), true);
    assert.deepEqual(calls.at(-1), { method: 'exec.approval.resolve', params: { id: 'allowed', decision: 'allow-once' } });
    emit(approval);
    emit({ event: 'chat', payload: { sessionKey, runId: 'actual-run', state: 'final', message: { content: 'Готово' } } });
    assert.deepEqual(messages, [
        { kind: 'progress', text: 'Запрашиваю выполнение команды на вашем ПК.\n\n```powershell\nGet-TimeZone\n```' },
        { kind: 'approval', id: 'allowed', command: 'C:\\Windows\\System32\\tzutil.exe /g', rememberable: true },
        { kind: 'completed', text: 'Готово' },
    ]);
    assert.equal(response.writableEnded, true);
});

test('an approval must identify the exact run, node and prepared command', () => {
    const run = { sessionKey: 'agent:printer:servicedesk-42', runId: 'run-42', nodeId: 'a'.repeat(64) };
    const request = {
        sessionKey: run.sessionKey, runId: run.runId, nodeId: run.nodeId, host: 'node',
        command: 'Restart-Service -Name Spooler -ErrorAction Stop',
        systemRunPlan: { argv: [
            'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
            '-NoProfile', '-NonInteractive', '-Command', 'Restart-Service -Name Spooler -ErrorAction Stop',
        ] },
    };
    const event = { event: 'exec.approval.requested', payload: { id: 'approval', request } };
    const result = readTaskEvent(event, run);
    assert.equal(result.kind, 'approval');
    assert.equal(result.id, 'approval');
    assert.equal(result.command, request.command);
    assert.equal(readTaskEvent({ ...event, payload: { ...event.payload, request: { ...request, runId: 'other' } } }, run), undefined);
    for (const changes of [{ nodeId: 'other' }, { host: 'gateway' },
        { systemRunPlan: { argv: ['cmd.exe'] } }]) {
        assert.deepEqual(readTaskEvent({ ...event, payload: { ...event.payload, request: { ...request, ...changes } } }, run),
            { kind: 'blocked', id: 'approval' });
    }
});

test('the relay presents one-time approval for reading the Windows time zone', () => {
    const run = { sessionKey: 'agent:support:servicedesk-42', runId: 'run-42', nodeId: 'a'.repeat(64) };
    const executable = 'C:\\Windows\\System32\\tzutil.exe';
    const command = `${executable} /g`;
    const wrapped = ['C:\\Windows\\System32\\cmd.exe', '/d', '/s', '/c', command];
    const eventFor = (argv) => ({
        event: 'exec.approval.requested',
        payload: { id: 'approval', request: { ...run, host: 'node', systemRunPlan: { argv } } },
    });

    for (const argv of [[executable, '/g'], wrapped]) {
        assert.deepEqual(readTaskEvent(eventFor(argv), run), { kind: 'approval', id: 'approval', command, rememberable: true });
    }
    for (const argv of [[executable, '/s', 'UTC'], [...wrapped, 'extra'],
        [...wrapped.slice(0, -1), `${command} & whoami`]]) {
        assert.deepEqual(readTaskEvent(eventFor(argv), run), { kind: 'blocked', id: 'approval' });
    }
});

test('concurrent readiness probes share one authenticated Gateway check', async () => {
    const nodeId = 'a'.repeat(64);
    let connections = 0;
    const relay = createTaskRelay({ port: 9002, token: 'test', agentId: 'support', nodeId }, () => {
        connections++;
        return {
            connection: Promise.resolve(),
            async request(method) {
                assert.equal(method, 'node.list');
                return { nodes: [{ nodeId, connected: true }] };
            },
            close() {},
        };
    });
    assert.deepEqual(await Promise.all([relay.probe(), relay.probe()]), [true, true]);
    assert.equal(await relay.probe(), true);
    assert.equal(connections, 1);
});

test('the relay does not start an agent run on a gateway with a second registered node', async () => {
    const nodeId = 'a'.repeat(64);
    const methods = [];
    const relay = createTaskRelay({ port: 9002, token: 'test', agentId: 'printer', nodeId }, () => ({
        connection: Promise.resolve(),
        async request(method) {
            methods.push(method);
            return { nodes: [{ nodeId, connected: true }, { nodeId: 'b'.repeat(64), connected: false }] };
        },
        close() {},
    }));
    const messages = [];
    const response = Object.assign(new EventEmitter(), {
        writeHead() {}, flushHeaders() {}, write(line) { messages.push(JSON.parse(line)); }, end() {},
    });
    await relay.start({ id: 'request', question: 'Не печатает', guidance: '' }, response);
    assert.deepEqual(methods, ['node.list']);
    assert.deepEqual(messages, [{ kind: 'failed' }]);
});
