/**
 * ローディング（設計書 §7.6「インラインのスケルトン（グレーの静かな 4 段・アニメは opacity のみ 150ms）」）。
 *
 * §7.0 の禁止事項（ループする `animate-pulse`）に触れないよう、**回転させない**静的なスケルトンにする。
 * 初回マウント時のみ opacity を 150ms で進める（それ以降は動かさない）。
 */

import { tokens } from "@/lib/design-tokens";

type SkeletonRow = {
  /** 行の幅（比率）。内容が短い行を再現するためだけの一時的な値ではなく、4 段の形を作る */
  width: string;
};

/** §7.6 の「静かな 4 段」の形（長い → 短い → 長め → 短い）。 */
const DEFAULT_ROWS: readonly SkeletonRow[] = [
  { width: "100%" },
  { width: "72%" },
  { width: "88%" },
  { width: "44%" },
] as const;

export function StateLoading({
  rows = 4,
  message = "読み込んでいます",
}: {
  rows?: number;
  message?: string;
}) {
  const lineCount = Math.max(1, Math.min(rows, 8));
  const shapes = Array.from({ length: lineCount }, (_unused, index) => {
    const base = DEFAULT_ROWS[index % DEFAULT_ROWS.length] ?? { width: "100%" };
    return base;
  });

  return (
    <div
      role="status"
      aria-live="polite"
      aria-atomic
      className="flex flex-col gap-1 py-2"
    >
      <p className="text-caption text-ink-muted">{message}</p>
      <ul className="flex flex-col gap-1" aria-hidden="true">
        {shapes.map((shape, index) => (
          <li
            key={`${shape.width}-${index}`}
            className="s-fade-in h-9 rounded-control bg-surface-raised"
            style={{
              width: shape.width,
              animationDuration: tokens.motion.durationSkeleton,
              animationTimingFunction: tokens.motion.ease,
            }}
          />
        ))}
      </ul>
    </div>
  );
}

/** スケルトン 1 行（一覧・詳細のロード中に使う。表の中にも置ける形）。 */
export function SkeletonLine({ width = "100%" }: { width?: string }) {
  return (
    <span
      aria-hidden="true"
      className="s-fade-in block h-9 rounded-control bg-surface-raised"
      style={{ width, animationDuration: tokens.motion.durationSkeleton }}
    />
  );
}
