import { describe, expect, it } from "vitest";
import { parsePlan, serializePlan } from "@/lib/planText";

describe("parsePlan", () => {
  it("标准标签文本往返无损", () => {
    const raw = "当前想法：看承接\n高开怎么办：追高只在前15分钟";
    const fields = parsePlan(raw);
    expect(fields[0]).toBe("看承接");
    expect(fields[1]).toBe("追高只在前15分钟");
    expect(serializePlan(fields)).toBe(raw);
  });

  it("无标签单行文本进0号字段且不丢失（旧next_day_plan兜底链路）", () => {
    expect(parsePlan("明天看承接量能")[0]).toBe("明天看承接量能");
  });

  it("无标签多行文本保留全部行", () => {
    expect(parsePlan("第一行\n第二行\n第三行")[0]).toBe("第一行\n第二行\n第三行");
  });

  it("无标签文本后接标签：同字段合并不覆盖", () => {
    // 自由文本与「当前想法」同属 0 号字段：显式标签在其后出现时合并保留两段
    const fields = parsePlan("自由文本\n当前想法：正经想法");
    expect(fields[0]).toBe("自由文本\n正经想法");
  });

  it("重复标签段也合并不覆盖", () => {
    const fields = parsePlan("当前想法：第一段\n当前想法：第二段");
    expect(fields[0]).toBe("第一段\n第二段");
  });

  it("标签正文里的续行归属该标签", () => {
    const fields = parsePlan("当前想法：首行\n续行");
    expect(fields[0]).toBe("首行\n续行");
  });

  it("空串与空行安全", () => {
    expect(parsePlan("")).toEqual({ 0: "" });
    expect(parsePlan("\n\n")).toEqual({ 0: "" });
    expect(serializePlan(parsePlan("\n\n"))).toBe("");
  });
});
