import { getUnitSize } from "@/utils/storageUtil";

type StorageGraphProps = {
  used: number;
  total: number;
};
export function StorageGraph({ used, total }: StorageGraphProps) {
  const percent = Math.round((used / total) * 100);

  return (
    <div className="flex w-full flex-col gap-2.5">
      <div className="flex w-full items-center justify-between gap-1">
        <div className="flex items-center gap-1">
          <div className="text-xs text-primary">{getUnitSize(used)}</div>
          <div className="text-xs text-primary">/</div>
          <div className="text-xs text-muted-foreground">
            {getUnitSize(total)}
          </div>
        </div>
        <div className="text-xs text-primary">{percent}%</div>
      </div>
      <div className="h-5 overflow-hidden rounded-md bg-[#E5E5E5] dark:bg-[#404040]">
        <div
          data-testid="storage-used"
          className="h-full bg-[#008FFB] opacity-85 transition-[width]"
          style={{ width: `${Math.min(percent || 0, 100)}%` }}
        />
      </div>
    </div>
  );
}
