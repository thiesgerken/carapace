import { cpSync, existsSync, globSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';

const output = 'src/content/docs';
mkdirSync(`${output}/docs`, { recursive: true });

function page(path, title, body) {
  const file = `${output}/${path}`;
  const markdown = `---\ntitle: ${JSON.stringify(title)}\n---\n${body}`;
  // Avoid invalidating every page in Astro's live preview on each save.
  if (!existsSync(file) || readFileSync(file, 'utf8') !== markdown) writeFileSync(file, markdown);
}

page('index.md', 'Overview', readFileSync('../README.md', 'utf8'));
for (const path of globSync('docs/*.md', { cwd: '..' })) {
  const source = readFileSync(`../${path}`, 'utf8');
  const heading = /^# (.+)\r?\n/.exec(source);
  if (!heading) throw new Error(`${path} must start with an H1`);
  page(path, heading[1], source.slice(heading[0].length));
}
for (const path of globSync('docs/*.md', { cwd: output })) {
  if (!existsSync(`../${path}`)) rmSync(`${output}/${path}`);
}

rmSync('public/docs/assets', { recursive: true, force: true });
cpSync('../docs/assets', 'public/docs/assets', { recursive: true });
