import { satteri } from '@astrojs/markdown-satteri';
import starlight from '@astrojs/starlight';
import { defineConfig } from 'astro/config';
import { base, origin, sourceLinks } from './links.mjs';

// Parsing embedded HTML preserves language-* classes but drops the metadata
// Expressive Code uses to identify fences (including Mermaid).
const fenceLanguages = {
  name: 'fence-languages',
  element: {
    filter: ['code'],
    visit(node, ctx) {
      const language = node.properties.className?.find((name) => name.startsWith('language-'));
      if (language) ctx.setField(node, 'data', { lang: language.slice('language-'.length) });
    },
  },
};

export default defineConfig({
  site: origin,
  base,
  markdown: {
    processor: satteri({
      features: { rawHtml: true, smartPunctuation: false },
      hastPlugins: [sourceLinks, fenceLanguages],
    }),
  },
  integrations: [
    starlight({
      title: 'carapace',
      logo: {
        light: '../docs/assets/logo-light.svg',
        dark: '../docs/assets/logo-dark.svg',
        replacesTitle: true,
      },
      favicon: '/docs/assets/icon.svg',
      expressiveCode: { shiki: { langAlias: { env: 'dotenv' } } },
      social: [{ icon: 'github', label: 'GitHub', href: 'https://github.com/thiesgerken/carapace' }],
      customCss: ['./src/site.css'],
      components: { MarkdownContent: './src/MarkdownContent.astro' },
      sidebar: [
        { label: 'Installation', items: [
          { slug: 'docs/quickstart', label: 'Docker Compose' },
          { slug: 'docs/kubernetes', label: 'Kubernetes' },
          'docs/backup-and-restore',
        ] },
        { label: 'Using carapace', items: [
          'docs/before-you-chat', 'docs/session-controls', 'docs/budgets-and-cost',
          'docs/artifacts', 'docs/automations', 'docs/notifications',
          'docs/memory', 'docs/persistent-context', 'docs/compaction', 'docs/debug-view',
        ] },
        { label: 'Skills', items: [
          'docs/skills', 'docs/skill-flakes', 'docs/sharing-skills',
        ] },
        { label: 'Accounts and administration', items: [
          'docs/auth', 'docs/chatgpt-subscription', 'docs/credentials', 'docs/git',
        ] },
        { label: 'Architecture', items: [
          { slug: 'docs/architecture', label: 'Overview' },
          'docs/sessions',
          { slug: 'docs/security', label: 'Security' },
          { slug: 'docs/sandbox', label: 'Sandbox' },
          'docs/builder',
        ] },
        { label: 'Development', items: [
          'docs/development', 'docs/screenshots', 'docs/checks-and-releases',
          'docs/python-module-map', 'docs/websocket-session',
        ] },
      ],
    }),
  ],
});
