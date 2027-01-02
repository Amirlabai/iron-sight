import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import { defineConfig, globalIgnores } from 'eslint/config'

export default defineConfig([
  globalIgnores(['dist', 'node_modules', 'dev-dist', '**/*.min.js']),
  {
    files: ['vite.config.js', 'scripts/**/*.mjs'],
    languageOptions: {
      globals: globals.node,
    },
  },
  {
    files: ['**/*.{js,jsx}'],
    extends: [
      js.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: {
        ...globals.browser,
        __APP_VERSION__: 'readonly',
      },
      parserOptions: {
        ecmaVersion: 'latest',
        ecmaFeatures: { jsx: true },
        sourceType: 'module',
      },
    },
    rules: {
      // ESLint does not count a JSX tag as a use, so <Icon /> and <motion.div> look unused.
      'no-unused-vars': ['error', { varsIgnorePattern: '^([A-Z_]|motion$)', argsIgnorePattern: '^[A-Z]' }],
    },
  },
  {
    files: ['src/prerender.jsx'],
    rules: { 'react-refresh/only-export-components': 'off' },
  },

  // BASELINE: 11 existing findings in map and animation code that works in production.
  // They are warnings only in the files listed here; every other file gets errors.
  // Delete a file's entry when that file is fixed. Do not add new files.
  //   react-hooks/refs (8): MapViewer 2, TrackingDrone 2, MotionRegistrars 1,
  //     TacticalMotionLayer 1, AlertPreferencesPanel 1, Sidebar 1
  //   react-hooks/set-state-in-effect (1): AccessibilityToolbar
  //   react-refresh/only-export-components (2): TacticalMotionLayer, FilterCarousel
  {
    files: ['src/components/Map/MapViewer.jsx'],
    rules: { 'react-hooks/refs': 'warn' },
  },
  {
    files: ['src/components/Map/TrackingDrone.jsx'],
    rules: { 'react-hooks/refs': 'warn' },
  },
  {
    files: ['src/components/Map/MotionRegistrars.jsx'],
    rules: { 'react-hooks/refs': 'warn' },
  },
  {
    files: ['src/components/Map/TacticalMotionLayer.jsx'],
    rules: {
      'react-hooks/refs': 'warn',
      'react-refresh/only-export-components': ['warn', { allowConstantExport: true }],
    },
  },
  {
    files: ['src/components/Settings/AlertPreferencesPanel.jsx'],
    rules: { 'react-hooks/refs': 'warn' },
  },
  {
    files: ['src/components/Sidebar/Sidebar.jsx'],
    rules: { 'react-hooks/refs': 'warn' },
  },
  {
    files: ['src/components/AccessibilityToolbar.jsx'],
    rules: { 'react-hooks/set-state-in-effect': 'warn' },
  },
  {
    files: ['src/components/Sidebar/FilterCarousel.jsx'],
    rules: { 'react-refresh/only-export-components': ['warn', { allowConstantExport: true }] },
  },
])
