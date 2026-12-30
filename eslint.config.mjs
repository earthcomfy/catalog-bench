import js from "@eslint/js";
import globals from "globals";
export default [
  js.configs.recommended,
  { files: ["presentation/edition.js"], languageOptions: { globals: globals.browser } },
  { files: ["*.mjs", "presentation/*.mjs"], languageOptions: { globals: globals.node } },
  {
    files: ["presentation/export.mjs"],
    languageOptions: { globals: { Image: "readonly", document: "readonly" } },
  },
];
