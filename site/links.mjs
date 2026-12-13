import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { relative } from 'node:path';
import { fileURLToPath } from 'node:url';

export const origin = 'https://thiesgerken.github.io';
export const base = '/carapace/';

function repositoryPaths() {
  const files = process.env.REPO_FILES
    ? JSON.parse(readFileSync(process.env.REPO_FILES, 'utf8'))
    : execFileSync('git', ['ls-files', '-co', '--exclude-standard', '-z'], {
        cwd: '..',
        encoding: 'utf8',
      }).split('\0');
  const paths = new Map();
  for (const file of files) {
    paths.set(file, 'blob');
    for (let i = file.indexOf('/'); i !== -1; i = file.indexOf('/', i + 1)) {
      paths.set(file.slice(0, i), 'tree');
    }
  }
  return paths;
}

let paths;

function resolveLink(value, source) {
  const url = new URL(value, `${origin}/${source}`);
  const path = decodeURIComponent(url.pathname.slice(1));
  const suffix = url.search + url.hash;
  if (path === 'README.md' || path === 'index.md') return base + suffix;
  if (path.startsWith('docs/')) return base + url.pathname.slice(1).replace(/\.md$/, '/') + suffix;

  paths ??= repositoryPaths();
  const kind = paths.get(path.replace(/\/$/, ''));
  if (!kind) throw new Error(`${source}: unknown repository target ${value}`);
  return `https://github.com/thiesgerken/carapace/${kind}/main${url.pathname}${suffix}`;
}

// Resolve both Markdown and raw HTML before Astro changes the page's directory.
export const sourceLinks = {
  name: 'carapace-source-links',
  element: {
    filter: ['a', 'img', 'source'],
    visit(node, ctx) {
      for (const key of ['href', 'src', 'srcSet']) {
        const value = node.properties[key];
        if (!value || value.startsWith('#') || value.startsWith('/') || URL.canParse(value)) continue;
        const source = relative('src/content/docs', fileURLToPath(ctx.fileURL));
        ctx.setProperty(node, key, resolveLink(value, source));
        // Astro queues Markdown images before this pass. Public assets need no Vite import.
        if (key === 'src') ctx.data.astro.localImagePaths.delete(decodeURI(value));
      }
    },
  },
};
