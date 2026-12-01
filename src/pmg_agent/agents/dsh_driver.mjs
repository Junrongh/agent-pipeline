// One-shot native DSH driver. Presets are composed by the official registry.
import { createRequire } from 'node:module';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';
import { readFile, writeFile, mkdtemp, rm } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const project = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');
const modules = join(project, 'agent-state/dsh/runtime/node_modules');
const require = createRequire(join(modules, '_pmg.cjs'));
const native = async (name) => import(pathToFileURL(require.resolve(name)).href);
const presets = new Set(['minimal', 'standard', 'ptc', 'cordis']);

export async function compose(preset, patchPath, { check = false } = {}) {
  if (!presets.has(preset)) throw new Error(`Unknown DSH agent preset: ${preset}`);
  const { load, dump } = require('js-yaml');
  const { entryListSchema } = await native('@deepseek-ai/cordis-plugin-include');
  const { boot, composeEntries } = await native('@deepseek-ai/dsh-app-boot');
  const parse = async (path) => load(await readFile(path, 'utf8'), { schema: entryListSchema });
  const base = await parse(join(modules, '@deepseek-ai/dsh-base/cordis.patch.yml'));
  const web = await parse(join(modules, '@deepseek-ai/dsh-web-app/cordis.patch.yml'));
  // Reuse the shipped host/agent split, without mounting its HTTP/UI entries.
  const hostOverrides = web.filter((row) => !row.insert);
  const hostIds = new Set(['agent-preset-registry', 'subagent-model-selection-settings',
    'cordis-host-runner', 'cordis-inspect-providers']);
  const hostRows = web.flatMap((row) => row.insert ?? []).filter((row) => hostIds.has(row.id));
  const definition = await parse(join(modules, `@deepseek-ai/dsh-web-app/presets/${preset}.patch.yml`));
  const overlay = patchPath ? await parse(patchPath) : [];
  if (check) globalThis.fetch = () => { throw new Error('Network request forbidden during composition check'); };
  const rows = composeEntries([base, hostOverrides, [{ insert: hostRows }], definition,
    overlay, [
      { id: 'session-title-llm', disabled: true },
      { id: 'session-telemetry-otel', disabled: true },
    ]], (message) => { throw new Error(message); });
  const temporary = await mkdtemp(join(dirname(modules), 'preset-'));
  const configPath = join(temporary, 'cordis.yml');
  let ctx;
  try {
    await writeFile(configPath, dump(rows, { schema: entryListSchema }));
    ctx = await boot('pmg-dsh', configPath, [], undefined, pathToFileURL(join(modules, '_pmg.js')).href);
    if (process.env.PMG_DSH_PIPELINE_TOOLS) {
      const settingsPath = process.env.PMG_DSH_PIPELINE_TOOLS;
      const settings = JSON.parse(await readFile(settingsPath, 'utf8'));
      const images = new Set(Object.values(settings.images).map(path => resolve(path)));
      const definitions = settings.catalog ? {
        list_libraries: ['pattern', 'List SAT libraries matching a glob.'],
        describe_library: ['name', 'Look up SAT library parameters and ports.'],
        query_pysbs_docs: ['query', 'Search the installed PySBS API documentation for a symbol and its signature.'],
      } : {};
      const { defineTool } = await native('@deepseek-ai/dsh-tools');
      for (const [name, [key, description]] of Object.entries(definitions)) {
        ctx.tools.register(defineTool({
          name, description,
          parameters: { [key]: { type: 'string', required: true } },
          output: { schema: { type: 'string' }, render: (_, value) => [{ type: 'text', text: value }] },
          async execute(args, execution) {
            const { stdout } = await promisify(execFile)(settings.python,
              ['-I', settings.server, settingsPath, name, JSON.stringify(args)], { signal: execution.signal });
            return JSON.parse(stdout).content[0].text;
          },
        }));
      }
      ctx.tools.guard(call => {
        if (Object.hasOwn(definitions, call.name) || call.name === 'reference_image_assistant') return;
        if (call.name === 'read_image' && typeof call.arguments?.file_path === 'string' &&
            images.has(resolve(call.arguments.file_path))) return;
        return 'Only the staged image attachments and the read-only SAT catalog are available.';
      });
    }
    const resolved = await ctx.agentPresets.resolve(preset);
    const selection = ctx.agentDefaultModel.currentSelection();
    const { installModelSelection } = await native('@deepseek-ai/dsh-agent');
    const { agent } = await ctx.agents.create({
      sessionId: `session-${randomUUID()}`,
      meta: { cwd: process.cwd(), agentPreset: resolved.id },
      agentOptions: { provider: selection.provider, model: selection.model },
      setup: async (agentCtx) => {
        installModelSelection(agentCtx, { current: selection, assembled: undefined });
        await ctx.agentPresets.mount(agentCtx, resolved.id);
      },
    });
    await agent.whenIdle();
    return { ctx, agent, cleanup: async () => {
      await ctx.fiber.dispose();
      await rm(temporary, { recursive: true, force: true });
    } };
  } catch (error) {
    await ctx?.fiber.dispose();
    await rm(temporary, { recursive: true, force: true });
    throw error;
  }
}

async function main() {
  const [preset, patchPath, ...args] = process.argv.slice(2);
  const check = args.includes('--check-composition');
  const json = args.includes('--json');
  const sessionIndex = args.indexOf('--session-id');
  if (sessionIndex !== -1) throw new Error('--session-id is not supported by the preset driver; start a fresh session');
  const positional = args.filter((arg) => arg !== '--json' && arg !== '--check-composition');
  if (positional.length > 1 || positional.some((arg) => arg.startsWith('-') && arg !== '-')) {
    throw new Error('Preset headless accepts [--json] [task|-]');
  }
  let task;
  if (!check) {
    task = positional[0];
    if (task === undefined || task === '-') {
      const chunks = [];
      for await (const chunk of process.stdin) chunks.push(chunk);
      task = Buffer.concat(chunks).toString('utf8');
    }
    if (!task.trim()) throw new Error('A nonempty task is required');
  }
  const runtime = await compose(preset, patchPath, { check });
  const { ctx, agent } = runtime;
  try {
    if (check) {
      await ctx.sessions.flush(agent.session);
      const { scopeOf } = await native('@deepseek-ai/dsh-scope');
      const assembly = await ctx.systemPrompt.assemble({ scope: scopeOf(agent.ctx) });
      process.stdout.write(JSON.stringify({ type: 'composition', header: agent.session.header,
        selection: ctx.agentDefaultModel.currentSelection(),
        sandboxPolicy: ctx.sandboxPolicy.resolve({ session: agent.session }),
        tools: assembly.tools.map((tool) => tool.name),
        registeredTools: ctx.tools.schemas(scopeOf(agent.ctx)).map((tool) => tool.name),
        sections: assembly.sections }) + '\n');
      return;
    }
    // Reuse the installed runner's durable text/reasoning/tool projection.
    const headlessDir = dirname(require.resolve('@deepseek-ai/dsh-headless'));
    const { readdir } = await import('node:fs/promises');
    const projections = (await readdir(headlessDir)).filter((file) => /^json-stream-.*\.js$/.test(file));
    if (projections.length !== 1) throw new Error('Installed DSH JSON projection is unavailable');
    const { n: projectJsonRun } = await import(pathToFileURL(join(headlessDir, projections[0])).href);
    const sink = { write(line) {
      const event = JSON.parse(line);
      if (event.type === 'session') event.agentPreset = agent.session.header.agentPreset;
      process.stdout.write(JSON.stringify(event) + '\n');
    } };
    const projection = json ? projectJsonRun(ctx, agent, sink, { cwd: process.cwd() }) : undefined;
    // The headless projection reports only its root session. A reference-image
    // assistant makes separate model requests within this invocation's runtime.
    const stopUsage = json && process.env.PMG_DSH_PIPELINE_TOOLS && ctx.on('session/event', (session, event) => {
      if (!['assistant/attempt', 'assistant/message'].includes(event.type)) return;
      const stream = event.data.stream ?? [];
      const detail = stream.map(chunk => chunk.chunk?.usage).filter(Boolean).at(-1);
      sink.write(JSON.stringify({ type: 'pmg_request_usage', sessionId: session.header.id,
        parentSession: session.header.parentSession, model: event.data.message?.source?.model,
        usage: event.data.usage || detail ? { ...event.data.usage, ...detail } : null }));
    });
    try {
      const { createUserMessage } = await native('@deepseek-ai/dsh-llm');
      agent.followup(createUserMessage({ content: [{ type: 'text', text: task }], source: { kind: 'user' } }));
      await agent.whenIdle();
      await ctx.sessions.flush(agent.session);
      let text = '';
      let reason;
      for (let seq = 0; seq < agent.session.seq; seq++) {
        const event = agent.session.eventAt(seq);
        if (event.type === 'assistant/message') {
          const joined = event.data.message.content.filter((block) => block.type === 'text').map((block) => block.text).join('');
          if (joined) text = joined;
        }
        if (event.type === 'turn/end') reason = event.data.reason;
      }
      if (projection) projection.finish(text);
      else process.stdout.write(text + '\n');
      if (reason?.kind === 'error') console.error(`dsh: ${reason.error.code}: ${reason.error.message}`);
      process.exitCode = reason?.kind === 'completed' ? 0 : 1;
    } finally { if (stopUsage) stopUsage(); projection?.dispose(); }
  } finally { await runtime.cleanup(); }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((error) => { console.error(error.message); process.exitCode = 1; });
}
