import { execFile } from 'node:child_process';
import { timingSafeEqual } from 'node:crypto';
import { createServer } from 'node:http';
import { promisify } from 'node:util';
import { buildDesktopCall, buildNodeCall, operation, readDesktopResult, readNodeResult } from './protocol.mjs';
import { createTaskRelay } from './openclaw-task.mjs';

const key = Buffer.from(process.env.SD_DIAGNOSTICS_BRIDGE_KEY ?? '');
const nodeId = process.env.SD_DIAGNOSTICS_NODE_ID;
const cli = process.env.SD_DIAGNOSTICS_OPENCLAW_BIN || 'openclaw';
const bind = process.env.SD_DIAGNOSTICS_BIND || '127.0.0.1';
const port = Number(process.env.SD_DIAGNOSTICS_PORT || '18870');
const run = promisify(execFile);
if (key.length < 32) throw new Error('Set SD_DIAGNOSTICS_BRIDGE_KEY (at least 32 bytes)');
buildDesktopCall(nodeId, 'catalog', {});
const expected = Buffer.concat([Buffer.from('Bearer '), key]);
const cliEnvironment = { ...process.env };
delete cliEnvironment.SD_DIAGNOSTICS_BRIDGE_KEY;
delete cliEnvironment.SD_OPENCLAW_TASK_GATEWAY_TOKEN;
let busy = false;
const taskRelay = createTaskRelay({
    nodeId, port: Number(process.env.SD_OPENCLAW_TASK_GATEWAY_PORT || '9002'),
    token: process.env.SD_OPENCLAW_TASK_GATEWAY_TOKEN, agentId: process.env.SD_OPENCLAW_TASK_AGENT,
});

async function readTaskBody(request) {
    let body = '';
    request.setEncoding('utf8');
    for await (const chunk of request.iterator({ destroyOnReturn: false })) {
        body += chunk;
        if (Buffer.byteLength(body) > 24000) throw new Error('Request too large');
    }
    const input = JSON.parse(body);
    if (!input || !/^[a-f0-9-]{36}$/.test(input.id)) throw new Error('Invalid task ID');
    return input;
}

createServer(async (request, response) => {
    const send = (status, body) => {
        request.resume();
        response.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' });
        response.end(JSON.stringify(body));
    };
    const auth = Buffer.from(request.headers.authorization || '');
    if (auth.length !== expected.length || !timingSafeEqual(auth, expected)) return send(401, { error: 'Unauthorized' });
    const name = /^\/diagnostics\/([a-z_]+)$/.exec(request.url)?.[1];
    if (request.method !== 'POST' || !name) return send(404, { error: 'Not found' });
    if (request.headers['x-diagnostics-node-id'] !== nodeId) return send(409, { error: 'Node binding mismatch' });
    if (name === 'delegate_status') {
        if (!taskRelay || !(await taskRelay.probe().catch(() => false))) {
            return send(503, { error: 'Task delegation unavailable' });
        }
        request.resume();
        response.writeHead(204, { 'cache-control': 'no-store' });
        return response.end();
    }
    if (name === 'delegate_task' || name === 'delegate_decision') {
        if (!taskRelay) return send(503, { error: 'Task delegation unavailable' });
        let input;
        try { input = await readTaskBody(request); } catch { return send(400, { error: 'Invalid task request' }); }
        try {
            if (name === 'delegate_task') {
                if (typeof input.question !== 'string' || !input.question.trim() || input.question.length > 2000
                    || typeof input.guidance !== 'string' || input.guidance.length > 4000) {
                    return send(400, { error: 'Invalid task context' });
                }
                if (!(await taskRelay.start(input, response))) return send(429, { error: 'A task is already running' });
                return;
            }
            if (typeof input.approved !== 'boolean' || typeof input.approvalId !== 'string' || !input.approvalId) {
                return send(400, { error: 'Invalid approval decision' });
            }
            if (!(await taskRelay.decide(input))) return send(409, { error: 'Approval is no longer pending' });
            return send(200, { accepted: true });
        } catch {
            if (!response.headersSent) return send(502, { error: 'OpenClaw task unavailable' });
            response.end();
            return;
        }
    }
    const desktopRoute = name === 'catalog' || name === 'run';
    if (!desktopRoute) {
        try {
            if (operation(name).changesState) return send(404, { error: 'Use the desktop operation route' });
        } catch {
            return send(404, { error: 'Unknown diagnostic' });
        }
    }
    if (busy) return send(429, { error: 'A check is already running' });
    busy = true;
    let stage = 'invoke';
    try {
        let parameters = {};
        if (name === 'run') {
            let body = '';
            request.setEncoding('utf8');
            for await (const chunk of request.iterator({ destroyOnReturn: false })) {
                body += chunk;
                if (Buffer.byteLength(body) > 4096) return send(413, { error: 'Desktop operation request too large' });
            }
            try { parameters = JSON.parse(body); } catch { return send(400, { error: 'Invalid JSON' }); }
            if (!parameters || typeof parameters !== 'object' || Array.isArray(parameters)) {
                return send(400, { error: 'Invalid desktop operation request' });
            }
        }
        const args = desktopRoute ? buildDesktopCall(nodeId, name, parameters) : buildNodeCall(nodeId, name);
        const { stdout } = await run(cli, args, {
            env: cliEnvironment, timeout: 24000, maxBuffer: 65536,
        });
        stage = 'validate_result';
        const result = desktopRoute ? readDesktopResult(stdout) : readNodeResult(stdout, name);
        console.info('Diagnostics completed', { operation: name });
        send(200, result);
    } catch (error) {
        console.warn('Diagnostics failed', {
            operation: name, stage, exitCode: Number.isInteger(error?.code) ? error.code : undefined,
            processKilled: error?.killed === true,
        });
        send(502, { error: 'OpenClaw diagnostic unavailable' });
    } finally {
        busy = false;
    }
}).listen(port, bind, function () {
    console.log(`Diagnostics bridge listening on ${bind}:${this.address().port}`);
});
