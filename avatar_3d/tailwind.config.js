/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        neonPink: '#ff3b9a',
        neonCyan: '#00e5ff',
        cyberNavy: '#06030b',
      },
    },
  },
  plugins: [],
};
