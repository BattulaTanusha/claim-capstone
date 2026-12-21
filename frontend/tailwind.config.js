/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        atlas: {
          canvas: "#f6f7fb",
          surface: "#ffffff",
          ink: "#202338",
          muted: "#82869b",
          line: "#e9eaf1",
          primary: "#6d5ce8",
          "primary-hover": "#5948d1",
          "primary-soft": "#f0edff",
          mint: "#e6f7f1",
          green: "#259773",
          amber: "#f7edd9",
          orange: "#c78020",
          rose: "#fae9ed",
          red: "#cf596a",
          sidebar: "#23243a",
          "sidebar-muted": "#a7a8bc",
        },
      },
      spacing: {
        18: "4.5rem",
        22: "5.5rem",
      },
      fontFamily: {
        sans: [
          "Inter",
          "ui-sans-serif",
          "system-ui",
          "-apple-system",
          "BlinkMacSystemFont",
          "Segoe UI",
          "sans-serif",
        ],
      },
      boxShadow: {
        card: "0 2px 10px rgba(34, 36, 58, 0.035)",
        float: "0 18px 48px rgba(34, 36, 58, 0.14)",
      },
    },
  },
  plugins: [],
};
