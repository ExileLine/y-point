import { forwardRef, type ReactNode } from "react";
import { Select, type RefSelectProps, type SelectProps } from "antd";

type ModelOption = { value: number; label: ReactNode; disabled?: boolean; searchText?: string };
type Props = Omit<SelectProps<number, ModelOption>, "mode" | "options"> & {
  options: ModelOption[];
  missingLabel?: string;
};

export default forwardRef<RefSelectProps, Props>(function ModelSelector({ options, missingLabel = "当前不可用", value, ...props }, ref) {
  const missing = value != null && !options.some(option => option.value === value);
  const available = missing ? [{ value, label: `模型 #${value} · ${missingLabel}`, disabled: true }, ...options] : options;
  return <Select<number, ModelOption> ref={ref} {...props} value={value} options={available} showSearch
    filterOption={(input, option) => (option?.searchText ?? (typeof option?.label === "string" ? option.label : ""))
      .toLowerCase().includes(input.toLowerCase())} />;
});
