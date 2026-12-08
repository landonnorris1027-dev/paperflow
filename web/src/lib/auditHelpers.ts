import type {
  AuditAnnotation,
  AuditAnnotationStatus,
  ReviewAnnotationColor,
  ReviewAnnotationStatus,
} from "../api/types";
import type { StatusDotKind } from "../components/ui/status-dot";

export function auditStatusToDotKind(status: AuditAnnotationStatus): StatusDotKind {
  if (status === "verified") return "verified";
  if (status === "mismatch") return "mismatch";
  if (status === "risk") return "risk";
  return "metric";
}

export function auditStatusLabel(status: AuditAnnotationStatus): string {
  if (status === "verified") return "已核验一致";
  if (status === "mismatch") return "存在冲突";
  if (status === "risk") return "审稿风险提示";
  return "待复核 / 需核对";
}

const STATUS_SEVERITY: Record<AuditAnnotationStatus, number> = {
  mismatch: 4,
  risk: 3,
  warning: 2,
  verified: 1,
};

export function worstAuditStatus(items: AuditAnnotation[]): AuditAnnotationStatus | null {
  let worst: AuditAnnotationStatus | null = null;
  let score = 0;
  for (const item of items) {
    const s = STATUS_SEVERITY[item.status];
    if (s > score) {
      score = s;
      worst = item.status;
    }
  }
  return worst;
}

export const ANNOTATION_COLOR_OPTIONS: ReadonlyArray<{
  id: ReviewAnnotationColor;
  label: string;
  dotClass: string;
  badgeClass: string;
}> = [
  {
    id: "yellow",
    label: "黄",
    dotClass: "bg-amber-400",
    badgeClass: "border-amber-300 bg-amber-50 text-amber-900",
  },
  {
    id: "blue",
    label: "蓝",
    dotClass: "bg-blue-500",
    badgeClass: "border-blue-200 bg-blue-50 text-blue-900",
  },
  {
    id: "green",
    label: "绿",
    dotClass: "bg-emerald-500",
    badgeClass: "border-emerald-200 bg-emerald-50 text-emerald-900",
  },
  {
    id: "red",
    label: "红",
    dotClass: "bg-rose-500",
    badgeClass: "border-rose-200 bg-rose-50 text-rose-900",
  },
  {
    id: "purple",
    label: "紫",
    dotClass: "bg-violet-500",
    badgeClass: "border-violet-200 bg-violet-50 text-violet-900",
  },
];

export function annotationColorMeta(color: ReviewAnnotationColor) {
  return (
    ANNOTATION_COLOR_OPTIONS.find((item) => item.id === color) ?? ANNOTATION_COLOR_OPTIONS[0]
  );
}

export const REVIEW_ANNOTATION_STATUS_LABEL: Record<ReviewAnnotationStatus, string> = {
  open: "待派发",
  bundled: "执行中",
  resolved: "已采纳",
  orphaned: "原文已改",
};
