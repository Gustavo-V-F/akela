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
