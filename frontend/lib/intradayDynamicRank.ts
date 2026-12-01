import type { IntradayCampMemberFlow } from "@/types";

export type DynamicFlowStatusKey =
  | "continuing_inflow"
  | "reflow"
  | "distribution"
  | "continuing_outflow"
  | "daily_inflow"
  | "daily_outflow"
  | "unconfirmed";

export type DynamicFlowStatus = {
  key: DynamicFlowStatusKey;
  label: string;
};

export type DynamicMemberRanking = {
  basis: "window" | "daily";
  inflows: IntradayCampMemberFlow[];
  outflows: IntradayCampMemberFlow[];
};

export function dynamicFlowStatus(member: IntradayCampMemberFlow): DynamicFlowStatus {
  const daily = member.flow_yi;
  const window = member.window_flow_yi;
  if (daily == null) return { key: "unconfirmed", label: "资金待确认" };
  if (window == null) {
    return daily >= 0
      ? { key: "daily_inflow", label: "累计流入" }
      : { key: "daily_outflow", label: "累计流出" };
  }
  if (daily >= 0 && window >= 0) return { key: "continuing_inflow", label: "持续流入" };
  if (daily < 0 && window >= 0) return { key: "reflow", label: "回流" };
  if (daily >= 0 && window < 0) return { key: "distribution", label: "冲高兑现" };
  return { key: "continuing_outflow", label: "持续流出" };
}

export function rankDynamicMembers(
  members: readonly IntradayCampMemberFlow[],
  limit = 6,
): DynamicMemberRanking {
  const basis = members.some((member) => member.window_flow_yi != null) ? "window" : "daily";
  const valueOf = (member: IntradayCampMemberFlow) => (
    basis === "window" ? member.window_flow_yi : member.flow_yi
  );
  const compare = (left: IntradayCampMemberFlow, right: IntradayCampMemberFlow, ascending = false) => {
    const direction = ascending ? 1 : -1;
    const valueOrder = (Number(valueOf(left)) - Number(valueOf(right))) * direction;
    if (valueOrder) return valueOrder;
    return (Number(left.flow_yi || 0) - Number(right.flow_yi || 0)) * direction;
  };
  const ranked = members.filter((member) => valueOf(member) != null);
  return {
    basis,
    inflows: ranked.filter((member) => Number(valueOf(member)) > 0).sort((a, b) => compare(a, b)).slice(0, limit),
    outflows: ranked.filter((member) => Number(valueOf(member)) < 0).sort((a, b) => compare(a, b, true)).slice(0, limit),
  };
}
