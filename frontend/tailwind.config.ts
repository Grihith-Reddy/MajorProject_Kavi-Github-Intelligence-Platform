import type { Config } from 'tailwindcss'
import forms from '@tailwindcss/forms'

export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      // The design tokens live in styles/kavi-system.css; Tailwind only adds these two.
      fontFamily: {
        sans: ['"Geist Variable"', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'monospace'],
      },
    },
  },
  plugins: [forms],
} satisfies Config
