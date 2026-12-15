// Patches the Sketch source for a static build. Fails if a pattern is not found.
import { readFileSync, writeFileSync } from 'node:fs';

function patch(file, from, to) {
  const text = readFileSync(file, 'utf8');
  if (!from.test(text)) throw new Error(`pattern not found in ${file}: ${from}`);
  writeFileSync(file, text.replace(from, to));
}

// Drop the Cloudflare analytics beacon.
patch('src/routes/__root.tsx', /\n\s*scripts: \[[\s\S]*?cloudflareinsights[\s\S]*?\n\s*\],/, '');

// Hash URLs (index.html#/inspect), so a static host needs no rewrites.
patch(
  'src/router.tsx',
  /import \{ createRouter as createTanStackRouter \} from '@tanstack\/react-router'/,
  "import { createHashHistory, createRouter as createTanStackRouter } from '@tanstack/react-router'",
);
patch(
  'src/router.tsx',
  /routeTree,\n/,
  "routeTree,\n    history: typeof window === 'undefined' ? undefined : createHashHistory(),\n",
);

// Highlight the current state on the inspect page. Snapshots sent by the browser
// inspector lose _nodes (XState's snapshot toJSON drops it), so resolve the active
// nodes from the state value with the machine Sketch already rebuilt.
patch(
  'src/routes/inspect.tsx',
  /function getActiveIds\(snapshot: ActorInfo\['snapshot'\]\): Set<string> \{\n  const nodes = \(snapshot as \{ _nodes\?: Array<\{ id: string \}> \} \| undefined\)\n    \?\._nodes;\n/,
  `function getActiveIds(snapshot: ActorInfo['snapshot'], machine?: AnyStateMachine): Set<string> {
  let nodes = (snapshot as { _nodes?: Array<{ id: string }> } | undefined)
    ?._nodes;
  const value = (snapshot as { value?: unknown } | undefined)?.value;
  if (!nodes && machine && value !== undefined) {
    try {
      nodes = machine.resolveState({ value: value as never, context: {} })._nodes;
    } catch {
      nodes = undefined;
    }
  }
`,
);
patch(
  'src/routes/inspect.tsx',
  /\(\) => getActiveIds\(selectedActor\?\.snapshot\),\n    \[selectedActor\?\.snapshot\],/,
  '() => getActiveIds(selectedActor?.snapshot, selectedActor?.machine),\n    [selectedActor?.snapshot, selectedActor?.machine],',
);
