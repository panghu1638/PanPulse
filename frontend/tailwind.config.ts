import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./app/**/*.{ts,tsx}",
    "./components/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      fontFamily: {
        sans: ["var(--font-ui)"],
        mono: ["var(--font-data)"],
      },
      colors: {
        up: "#ef5350",   // A股：红涨
        down: "#26a69a", // 绿跌
      },
    },
  },
  plugins: [],
};

export default config;
