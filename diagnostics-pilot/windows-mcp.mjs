import { execFile } from 'node:child_process';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { promisify } from 'node:util';
import { createApprovalVerifier, handleMcpRequest, operation } from './protocol.mjs';

if (process.platform !== 'win32') throw new Error('A Windows node is required');
const powershell = join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
const run = promisify(execFile);
const approvals = createApprovalVerifier(process.env.SD_DESKTOP_APPROVAL_KEY);
const openClawBridge = process.env.SD_DESKTOP_OPENCLAW_BRIDGE === 'true';
const commandEnvironment = { ...process.env };
delete commandEnvironment.SD_DESKTOP_APPROVAL_KEY;

for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
    let request;
    try {
        request = JSON.parse(line);
    } catch {
        process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' } })}\n`);
        continue;
    }
    const response = await handleMcpRequest(request, async (name) => {
        const { stdout } = await run(powershell, ['-NoProfile', '-NonInteractive', '-Command', operation(name).script], {
            windowsHide: true, timeout: 8000, maxBuffer: 4096, env: commandEnvironment,
        });
        return stdout.trim();
    }, approvals, { openClawBridge });
    if (response) process.stdout.write(`${JSON.stringify(response)}\n`);
}
