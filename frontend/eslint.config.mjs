import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";

export default defineConfig([
  ...nextVitals,
  ...nextTypescript,
  {
    rules: {
      "react-hooks/set-state-in-effect": "off",
    },
  },
  globalIgnores([
    ".next/**",
    // 生产构建产物目录（前端服务用 NEXT_DIST_DIR=.next-prod）：
    // 不忽略会扫出数千条生成物报错，淹没真实源码问题（8/22 审计 P2#6）
    ".next-prod/**",
    ".next-demo/**",
    "out/**",
    "coverage/**",
    "next-env.d.ts",
  ]),
]);
