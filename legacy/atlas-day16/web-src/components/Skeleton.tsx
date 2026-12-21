export interface SkeletonProps {
  lines?: number;
  className?: string;
}

export function Skeleton({ lines = 1, className = "" }: SkeletonProps) {
  return (
    <div aria-hidden="true" className={`space-y-2 ${className}`}>
      {Array.from({ length: Math.max(0, lines) }, (_, index) => (
        <div
          className={`h-3 animate-pulse rounded-full bg-atlas-line ${index === lines - 1 && lines > 1 ? "w-2/3" : "w-full"}`}
          key={index}
        />
      ))}
    </div>
  );
}
