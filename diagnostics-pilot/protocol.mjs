import { createHash, createHmac, randomUUID, timingSafeEqual } from 'node:crypto';

const operations = Object.freeze({
    windows_version: {
        label: 'Версия Windows',
        description: 'Check the Windows version and build.',
        script: '[Environment]::OSVersion.Version.ToString()',
        resultPattern: '^\\d+\\.\\d+\\.\\d+(?:\\.\\d+)?$',
    },
    system_disk_space: {
        label: 'Свободное место на системном диске',
        description: 'Check the available and total bytes on the Windows system drive.',
        script: '$disk = [IO.DriveInfo]::new($env:SystemDrive); "FreeBytes=$($disk.AvailableFreeSpace); TotalBytes=$($disk.TotalSize)"',
        resultPattern: '^FreeBytes=\\d+; TotalBytes=\\d+$',
    },
    print_spooler_status: {
        label: 'Состояние службы печати',
        description: 'Read the Windows Print Spooler service status.',
        script: '"Spooler=$((Get-Service -Name Spooler -ErrorAction Stop).Status)"',
        resultPattern: '^Spooler=(?:Stopped|StartPending|StopPending|Running|ContinuePending|PausePending|Paused)$',
    },
    restart_print_spooler: {
        label: 'Перезапуск службы печати',
        description: 'Restart the Windows Print Spooler service. Active print jobs may be interrupted.',
        changesState: true,
        effect: 'Может прервать текущую печать.',
        script: 'Restart-Service -Name Spooler -ErrorAction Stop; "Spooler=$((Get-Service -Name Spooler -ErrorAction Stop).Status)"',
        resultPattern: '^Spooler=Running$',
    },
    windows_time_zone: {
        label: 'Часовой пояс Windows',
        description: 'Read the configured Windows time zone.',
        script: '(Get-TimeZone -ErrorAction Stop).Id',
        resultPattern: '^[^\\r\\n]{1,120}$',
    },
});

export const CATALOG_TOOL = 'desktop_operation_catalog';
export const RUN_TOOL = 'desktop_operation_run';
const emptySchema = { type: 'object', properties: {}, additionalProperties: false };
const emptyArguments = (args) => args && typeof args === 'object' && !Array.isArray(args) && !Object.keys(args).length;
const validOutput = (spec, value) => typeof value === 'string' && new RegExp(spec.resultPattern).test(value);

function descriptor(id, spec) {
    const data = {
        id, version: spec.version ?? 1, label: spec.label, description: spec.description,
        changesState: spec.changesState ?? false, effect: spec.effect ?? '', command: spec.script,
        inputSchema: emptySchema, resultPattern: spec.resultPattern,
    };
    const fingerprint = createHash('sha256').update(JSON.stringify(data)).digest('hex');
    return { ...data, fingerprint };
}

export function operation(name) {
    if (!Object.hasOwn(operations, name)) throw new Error('Unknown diagnostic');
    return operations[name];
}

export function buildNodeCall(nodeId, name) {
    operation(name);
    return invoke(nodeId, name, {});
}

export function buildDesktopCall(nodeId, route, parameters) {
    if (route !== 'catalog' && route !== 'run') throw new Error('Unknown desktop route');
    return invoke(nodeId, route === 'catalog' ? CATALOG_TOOL : RUN_TOOL, parameters);
}

function invoke(nodeId, name, parameters) {
    if (!/^[a-f0-9]{64}$/.test(nodeId)) throw new Error('Expected a signed OpenClaw node ID');
    return ['nodes', 'invoke', '--json', '--node', nodeId,
        '--command', 'mcp.tools.call.v1', '--invoke-timeout', '12000', '--timeout', '22000',
        '--params', JSON.stringify({ server: 'servicedesk-diagnostics', tool: name, arguments: parameters })];
}

function readText(stdout) {
    const envelope = JSON.parse(stdout);
    const result = envelope.payload ?? (envelope.payloadJSON ? JSON.parse(envelope.payloadJSON) : envelope);
    const output = result?.content?.[0]?.text;
    if (envelope.ok === false || result?.isError || result?.content?.length !== 1 ||
        result.content[0].type !== 'text' || typeof output !== 'string') {
        throw new Error('Invalid diagnostic result');
    }
    return output;
}

export function readNodeResult(stdout, name) {
    const output = readText(stdout);
    if (!validOutput(operation(name), output)) throw new Error('Invalid diagnostic result');
    return { operation: name, output };
}

export function readDesktopResult(stdout) {
    return JSON.parse(readText(stdout));
}

export function createApprovalVerifier(key = '') {
    if (Buffer.byteLength(key) < 32) return undefined;
    const challenge = randomUUID();
    const consumed = new Map();
    const verify = (contract, grant) => {
        const now = Date.now();
        for (const [nonce, expires] of consumed) {
            if (expires <= now) consumed.delete(nonce);
        }
        if (typeof grant?.nonce !== 'string' || !/^[a-f0-9-]{36}$/.test(grant.nonce) ||
            !Number.isSafeInteger(grant.expires) || grant.expires <= now || grant.expires > now + 60000 ||
            typeof grant.signature !== 'string' || !/^[a-f0-9]{64}$/.test(grant.signature) || consumed.has(grant.nonce)) {
            return false;
        }
        const expected = createHmac('sha256', key)
            .update([challenge, contract.id, contract.version, contract.fingerprint, grant.nonce, grant.expires].join('.')).digest();
        if (!timingSafeEqual(expected, Buffer.from(grant.signature, 'hex'))) return false;
        consumed.set(grant.nonce, grant.expires);
        return true;
    };
    return { challenge, verify };
}

export async function handleMcpRequest(request, run, approvals, { openClawBridge = false } = {}) {
    if (request?.id == null) return undefined;
    const result = (value) => ({ jsonrpc: '2.0', id: request.id, result: value });
    const error = (code, message) => ({ jsonrpc: '2.0', id: request.id, error: { code, message } });
    const textResult = (text) => result({ content: [{ type: 'text', text }] });
    switch (request.method) {
        case 'initialize': {
            const supported = ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05'];
            const version = request.params?.protocolVersion;
            return result({ protocolVersion: supported.includes(version) ? version : supported[0],
                capabilities: { tools: {} }, serverInfo: { name: 'servicedesk-diagnostics', version: '0.1.0' } });
        }
        case 'ping': return result({});
        case 'tools/list': {
            const desktopVisibility = openClawBridge ? {} : { _meta: { ui: { visibility: ['app'] } } };
            return result({ tools: [
                { name: CATALOG_TOOL, description: 'List supported ServiceDesk desktop operations.', inputSchema: emptySchema,
                    ...desktopVisibility },
                { name: RUN_TOOL, description: 'Run a versioned ServiceDesk desktop operation.',
                    inputSchema: { type: 'object', additionalProperties: false, required: ['id', 'version', 'fingerprint', 'parameters'],
                        properties: { id: { type: 'string' }, version: { type: 'integer' }, fingerprint: { type: 'string' },
                            parameters: { type: 'object' }, grant: { type: 'object' } } },
                    ...desktopVisibility },
                ...Object.entries(operations).filter(([, spec]) => !spec.changesState).map(([name, spec]) => ({
                    name, description: spec.description, inputSchema: { type: 'object', additionalProperties: false },
                    annotations: { readOnlyHint: !spec.changesState, idempotentHint: !spec.changesState, openWorldHint: false },
                    ...(spec.changesState && { _meta: { ui: { visibility: ['app'] } } }),
                })),
            ] });
        }
        case 'tools/call': {
            const name = request.params?.name;
            const args = request.params?.arguments ?? {};
            if (name === CATALOG_TOOL && emptyArguments(args)) {
                return textResult(JSON.stringify(Object.entries(operations)
                    .filter(([, spec]) => !spec.changesState || approvals)
                    .map(([id, spec]) => {
                        const contract = descriptor(id, spec);
                        return spec.changesState ? { ...contract, approvalChallenge: approvals.challenge } : contract;
                    })));
            }
            if (name === RUN_TOOL) {
                const { id, version, fingerprint, parameters, grant } = args;
                const spec = Object.hasOwn(operations, id) ? operations[id] : undefined;
                const contract = spec && descriptor(id, spec);
                if (!contract || contract.version !== version || contract.fingerprint !== fingerprint ||
                    !emptyArguments(parameters)) {
                    return error(-32602, 'Desktop operation contract or parameters rejected');
                }
                if (spec.changesState && !approvals?.verify(contract, grant)) {
                    return error(-32602, 'An unused ServiceDesk approval is required');
                }
                try {
                    const output = await run(id, parameters);
                    if (!validOutput(spec, output)) throw new Error('Invalid desktop operation output');
                    return textResult(JSON.stringify({ operation: id, output }));
                } catch {
                    return result({ isError: true, content: [{ type: 'text', text: 'Desktop operation failed' }] });
                }
            }
            if (!Object.hasOwn(operations, name) || operation(name).changesState || !emptyArguments(args)) {
                return error(-32602, 'Only argument-free diagnostic checks are supported');
            }
            try {
                const output = await run(name);
                if (!validOutput(operation(name), output)) throw new Error('Invalid diagnostic output');
                return result({ content: [{ type: 'text', text: output }] });
            } catch {
                return result({ isError: true, content: [{ type: 'text', text: 'Windows diagnostic failed' }] });
            }
        }
        default: return error(-32601, 'Method not found');
    }
}
