import { Button, Input, Space } from "antd";
import { Check, MessageCircleQuestion, Send, SkipForward } from "lucide-react";
import { useMemo, useState } from "react";

import type { AskUserOptionItem, InterruptItem } from "../api";

export interface AskUserSubmitPayload {
  selected_options: string[];
  custom_text: string;
  answer_text: string;
  skipped: boolean;
}

interface AskUserInterruptCardProps {
  interrupt: InterruptItem;
  submitting: boolean;
  onSubmit: (
    interruptUid: string,
    toolCallId: string | null,
    payload: AskUserSubmitPayload,
    status: "resolved" | "cancelled",
  ) => void;
}

function normalizeOptions(raw?: Array<string | AskUserOptionItem>): AskUserOptionItem[] {
  if (!Array.isArray(raw) || raw.length === 0) {
    return [];
  }
  const result: AskUserOptionItem[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    let label = "";
    let description = "";
    if (typeof item === "string") {
      label = item.trim();
    } else if (item && typeof item === "object") {
      label = String(item.label || "").trim();
      description = String(item.description || "").trim();
    }
    if (!label || seen.has(label)) {
      continue;
    }
    seen.add(label);
    result.push({ label, description: description || null });
  }
  return result;
}

/** 结构化 Ask User 交互式提问卡片（支持单选、多选、自定义补充说明与跳过）。 */
export function AskUserInterruptCard({ interrupt, submitting, onSubmit }: AskUserInterruptCardProps) {
  const req = interrupt.request_payload || {};
  const options = useMemo(() => normalizeOptions(req.options), [req.options]);
  const multiSelect = Boolean(req.multi_select);
  const hasOptions = options.length > 0;
  const allowCustom = hasOptions ? req.allow_custom !== false : true;
  const title = (req.title || interrupt.title || "需要你确认").trim();
  const question = (req.question || interrupt.prompt_text || "请补充或确认以下信息以便继续执行。").trim();
  const contextText = (req.context || "").trim();
  const placeholder =
    (req.placeholder || "").trim() ||
    (hasOptions ? "其他说明或补充约束（可选，可与选项组合提交）…" : "请输入你的回答或具体要求…");

  const [selectedOptions, setSelectedOptions] = useState<string[]>([]);
  const [customText, setCustomText] = useState("");

  const canSubmit = selectedOptions.length > 0 || customText.trim().length > 0;
  const modeLabel = hasOptions ? (multiSelect ? "多选" : "单选") : "文本回答";

  const toggleOption = (label: string) => {
    if (submitting) {
      return;
    }
    setSelectedOptions((prev) => {
      if (multiSelect) {
        return prev.includes(label) ? prev.filter((item) => item !== label) : [...prev, label];
      }
      return prev.includes(label) ? [] : [label];
    });
  };

  const handleConfirm = () => {
    if (submitting || !canSubmit) {
      return;
    }
    const cleanCustom = customText.trim();
    const parts: string[] = [];
    if (selectedOptions.length > 0) {
      parts.push(`已选择：${selectedOptions.join("、")}`);
    }
    if (cleanCustom) {
      parts.push(selectedOptions.length > 0 ? `补充说明：${cleanCustom}` : cleanCustom);
    }
    const answerText = parts.join("；");
    onSubmit(
      interrupt.interrupt_uid,
      interrupt.tool_call_id,
      {
        selected_options: selectedOptions,
        custom_text: cleanCustom,
        answer_text: answerText,
        skipped: false,
      },
      "resolved",
    );
  };

  const handleSkip = () => {
    if (submitting) {
      return;
    }
    onSubmit(
      interrupt.interrupt_uid,
      interrupt.tool_call_id,
      {
        selected_options: [],
        custom_text: "",
        answer_text: "",
        skipped: true,
      },
      "cancelled",
    );
  };

  return (
    <div className="yp-ask-card" role="region" aria-label={title}>
      <div className="yp-ask-card-header">
        <div className="yp-ask-card-title-row">
          <span className="yp-ask-card-icon" aria-hidden="true">
            <MessageCircleQuestion size={16} />
          </span>
          <span className="yp-ask-card-title">{title}</span>
          <span className="yp-ask-mode-pill">{modeLabel}</span>
        </div>
        <span className="yp-ask-wait-pill">等待你的确认</span>
      </div>

      <div className="yp-ask-question">{question}</div>
      {contextText ? <div className="yp-ask-context">{contextText}</div> : null}

      {hasOptions ? (
        <div className="yp-ask-options" role={multiSelect ? "group" : "radiogroup"} aria-label={question}>
          {options.map((opt) => {
            const isSelected = selectedOptions.includes(opt.label);
            return (
              <button
                key={opt.label}
                type="button"
                role={multiSelect ? "checkbox" : "radio"}
                aria-checked={isSelected}
                disabled={submitting}
                className={`yp-ask-option${isSelected ? " is-selected" : ""}`}
                onClick={() => toggleOption(opt.label)}
              >
                <span className={`yp-ask-option-indicator${multiSelect ? " is-checkbox" : " is-radio"}`}>
                  {isSelected ? <Check size={12} strokeWidth={2.8} /> : null}
                </span>
                <span className="yp-ask-option-body">
                  <span className="yp-ask-option-label">{opt.label}</span>
                  {opt.description ? <span className="yp-ask-option-desc">{opt.description}</span> : null}
                </span>
              </button>
            );
          })}
        </div>
      ) : null}

      {allowCustom ? (
        <div className="yp-ask-custom-wrap">
          {hasOptions ? <div className="yp-ask-custom-label">其他 / 补充说明（可选）</div> : null}
          <Input.TextArea
            value={customText}
            onChange={(ev) => setCustomText(ev.target.value)}
            placeholder={placeholder}
            disabled={submitting}
            autoSize={{ minRows: hasOptions ? 1 : 2, maxRows: 5 }}
            onKeyDown={(ev) => {
              if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter" && !ev.nativeEvent.isComposing) {
                ev.preventDefault();
                handleConfirm();
              }
            }}
          />
        </div>
      ) : null}

      <div className="yp-ask-footer">
        <Space size={8} wrap>
          <Button
            type="primary"
            size="small"
            icon={<Send size={13} />}
            loading={submitting}
            disabled={!canSubmit}
            onClick={handleConfirm}
          >
            提交回答
          </Button>
          <Button
            size="small"
            icon={<SkipForward size={13} />}
            disabled={submitting}
            onClick={handleSkip}
          >
            跳过，由模型自行决定
          </Button>
        </Space>
        {allowCustom ? <span className="yp-ask-shortcut-hint yp-hide-narrow">Cmd/Ctrl + Enter 快速提交</span> : null}
      </div>
    </div>
  );
}
