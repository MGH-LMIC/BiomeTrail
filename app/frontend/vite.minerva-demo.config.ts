import { defineConfig, mergeConfig } from 'vite';
import publicConfig from './vite.public.config';

// Local fixture harness only. The normal public build still mounts the unchanged App.
export default mergeConfig(publicConfig, defineConfig({
  plugins: [{
    name: 'synthetic-minerva-demonstration',
    transformIndexHtml: {
      order: 'pre',
      handler: html => html.replace('/src/public.tsx', '/tools/minerva-demo.tsx'),
    },
  }],
  build: { outDir: '../../artifacts/minerva-validation/demo-root' },
}));
