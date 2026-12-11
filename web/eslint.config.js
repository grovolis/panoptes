import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist"] },
  tseslint.configs.strictTypeChecked,
  {
    languageOptions: {
      parserOptions: {
        // The build's config runs in Node, with its own tsconfig.
        projectService: {
          allowDefaultProject: ["vite.config.ts", "budget.test.ts"],
          defaultProject: "tsconfig.node.json",
        },
        tsconfigRootDir: import.meta.dirname,
      },
    },
  },
  // The config file itself is not part of the TypeScript project.
  { files: ["**/*.js"], extends: [tseslint.configs.disableTypeChecked] },
);
