import { globSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fromHtml } from 'hast-util-from-html';
import { visit } from 'unist-util-visit';
import { base, origin } from './links.mjs';

const files = new Set(globSync('**/*', { cwd: 'dist', withFileTypes: true })
  .filter((entry) => entry.isFile())
  .map((entry) => relative('dist', join(entry.parentPath, entry.name))));
const anchors = new Map();
const links = [];
for (const file of files) {
  if (!file.endsWith('.html')) continue;
  const page = new URL(base + file.replace(/index\.html$/, ''), origin);
  const ids = new Set();
  anchors.set(file, ids);
  const tree = fromHtml(readFileSync(`dist/${file}`, 'utf8'));
  visit(tree, 'element', ({ tagName, properties: { id, href, src, srcSet, rel } }) => {
    if (id) ids.add(id);
    // Canonical URLs describe a route, not a resource (notably /404/ for 404.html).
    if (tagName === 'link' && rel.includes('canonical')) return;
    for (const value of [href, src, srcSet]) {
      if (!value) continue;
      const target = new URL(value, page);
      if (target.origin === origin) links.push({ file, target });
    }
  });
}

for (const { file, target } of links) {
  const path = decodeURIComponent(target.pathname.slice(base.length));
  const dest = path === '' || path.endsWith('/') ? `${path}index.html` : path;
  if (!target.pathname.startsWith(base) || !files.has(dest)) {
    throw new Error(`${file}: missing local target ${target.href}`);
  }
  if (target.hash && anchors.has(dest) && !anchors.get(dest).has(decodeURIComponent(target.hash.slice(1)))) {
    throw new Error(`${file}: missing fragment ${target.href}`);
  }
}
