import { Button, Input, Space } from "antd";
import { Check, MessageCircleQuestion, Send, SkipForward } from "lucide-react";
import { useMemo, useState } from "react";

import type { AskUserOptionItem, InterruptItem } from "../api";

export interface AskUserQuestionAnswer {
  id: string;
  question: string;
  selected_options: string[];
  custom_text: string;
  answer_text: string;
  skipped: boolean;
}

export interface AskUserSubmitPayload {
  selected_options: string[];
  custom_text: string;
  answer_text: string;
  skipped: boolean;
  answers?: AskUserQuestionAnswer[];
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

interface NormalizedQuestion {
  id: string;
  question: string;
  context: string;
  options: AskUserOptionItem[];
  multiSelect: boolean;
  allowCustom: boolean;
  placeholder: string;
}

interface DraftAnswer {
  selectedOptions: string[];
  customText: string;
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

function formatSingleAnswerText(selectedOptions: string[], customText: string): string {
  const cleanCustom = customText.trim();
  const parts: string[] = [];
  if (selectedOptions.length > 0) {
    parts.push(`已选择：${selectedOptions.join("、")}`);
  }
  if (cleanCustom) {
    parts.push(selectedOptions.length > 0 ? `补充说明：${cleanCustom}` : cleanCustom);
  }
  return parts.join("；");
}

/** 结构化 Ask User 交互式提问卡片（支持单题与单次多问题表单、单选/多选、自定义补充与跳过）。 */
export function AskUserInterruptCard({ interrupt, submitting, onSubmit }: AskUserInterruptCardProps) {
  const req = interrupt.request_payload || {};
  const questions = useMemo<NormalizedQuestion[]>(() => {
    const rawList = req.questions;
    if (Array.isArray(rawList) && rawList.length > 0) {
      return rawList
        .map((q, idx): NormalizedQuestion | null => {
          const cleanQ = (q?.question || "").trim();
          if (!cleanQ) return null;
          const opts = normalizeOptions(q.options);
          const hasOpts = opts.length > 0;
          return {
            id: (q.id || `q${idx + 1}`).trim(),
            question: cleanQ,
            context: (q.context || "").trim(),
            options: opts,
            multiSelect: Boolean(q.multi_select),
            allowCustom: hasOpts ? q.allow_custom !== false : true,
            placeholder:
              (q.placeholder || "").trim() ||
              (hasOpts ? "其他说明或补充约束（可选，可与选项组合提交）…" : "请输入你的回答或具体要求…"),
          };
        })
        .filter((item): item is NormalizedQuestion => Boolean(item));
    }

    const opts = normalizeOptions(req.options);
    const hasOpts = opts.length > 0;
    return [
      {
        id: "q1",
        question: (req.question || interrupt.prompt_text || "请补充或确认以下信息以便继续执行。").trim(),
        context: (req.context || "").trim(),
        options: opts,
        multiSelect: Boolean(req.multi_select),
        allowCustom: hasOpts ? req.allow_custom !== false : true,
        placeholder:
          (req.placeholder || "").trim() ||
          (hasOpts ? "其他说明或补充约束（可选，可与选项组合提交）…" : "请输入你的回答或具体要求…"),
      },
    ];
  }, [interrupt.prompt_text, req]);

  const isMultiQuestion = questions.length > 1;
  const title = (req.title || interrupt.title || (isMultiQuestion ? `请确认以下 ${questions.length} 个问题` : "需要你确认")).trim();

  const [answersById, setAnswersById] = useState<Record<string, DraftAnswer>>({});

  const getDraft = (qId: string): DraftAnswer => answersById[qId] || { selectedOptions: [], customText: "" };

  const answeredCount = questions.filter((q) => {
    const d = getDraft(q.id);
    return d.selectedOptions.length > 0 || d.customText.trim().length > 0;
  }).length;
  const canSubmit = answeredCount > 0;

  const toggleOption = (q: NormalizedQuestion, label: string) => {
    if (submitting) {
      return;
    }
    setAnswersById((prev) => {
      const cur = prev[q.id] || { selectedOptions: [], customText: "" };
      const nextSelected = q.multiSelect
        ? cur.selectedOptions.includes(label)
          ? cur.selectedOptions.filter((item) => item !== label)
          : [...cur.selectedOptions, label]
        : cur.selectedOptions.includes(label)
          ? []
          : [label];
      return { ...prev, [q.id]: { ...cur, selectedOptions: nextSelected } };
    });
  };

  const updateCustomText = (qId: string, val: string) => {
    setAnswersById((prev) => {
      const cur = prev[qId] || { selectedOptions: [], customText: "" };
      return { ...prev, [qId]: { ...cur, customText: val } };
    });
  };

  const handleConfirm = () => {
    if (submitting || !canSubmit) {
      return;
    }
    if (!isMultiQuestion) {
      const q = questions[0];
      const d = getDraft(q.id);
      const cleanCustom = d.customText.trim();
      const answerText = formatSingleAnswerText(d.selectedOptions, cleanCustom);
      onSubmit(
        interrupt.interrupt_uid,
        interrupt.tool_call_id,
        {
          selected_options: d.selectedOptions,
          custom_text: cleanCustom,
          answer_text: answerText,
          skipped: false,
        },
        "resolved",
      );
      return;
    }

    const answers: AskUserQuestionAnswer[] = questions.map((q) => {
      const d = getDraft(q.id);
      const cleanCustom = d.customText.trim();
      const itemSkipped = d.selectedOptions.length === 0 && cleanCustom.length === 0;
      const ansText = itemSkipped ? "跳过（由模型自行决定）" : formatSingleAnswerText(d.selectedOptions, cleanCustom);
      return {
        id: q.id,
        question: q.question,
        selected_options: d.selectedOptions,
        custom_text: cleanCustom,
        answer_text: ansText,
        skipped: itemSkipped,
      };
    });

    const summaryText = answers
      .map((a, idx) => {
        const shortQ = a.question.length > 28 ? `${a.question.slice(0, 28)}…` : a.question;
        return `${idx + 1}. ${shortQ} -> ${a.answer_text}`;
      })
      .join("；");

    onSubmit(
      interrupt.interrupt_uid,
      interrupt.tool_call_id,
      {
        selected_options: answers.flatMap((a) => a.selected_options),
        custom_text: answers
          .map((a) => a.custom_text)
          .filter(Boolean)
          .join("\n"),
        answer_text: summaryText,
        skipped: false,
        answers,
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

  const renderQuestionInputs = (q: NormalizedQuestion) => {
    const d = getDraft(q.id);
    const hasOptions = q.options.length > 0;
    return (
      <>
        {q.context ? <div className="yp-ask-context">{q.context}</div> : null}

        {hasOptions ? (
          <div className="yp-ask-options" role={q.multiSelect ? "group" : "radiogroup"} aria-label={q.question}>
            {q.options.map((opt) => {
              const isSelected = d.selectedOptions.includes(opt.label);
              return (
                <button
                  key={opt.label}
                  type="button"
                  role={q.multiSelect ? "checkbox" : "radio"}
                  aria-checked={isSelected}
                  disabled={submitting}
                  className={`yp-ask-option${isSelected ? " is-selected" : ""}`}
                  onClick={() => toggleOption(q, opt.label)}
                >
                  <span className={`yp-ask-option-indicator${q.multiSelect ? " is-checkbox" : " is-radio"}`}>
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

        {q.allowCustom ? (
          <div className="yp-ask-custom-wrap">
            {hasOptions ? <div className="yp-ask-custom-label">其他 / 补充说明（可选）</div> : null}
            <Input.TextArea
              value={d.customText}
              onChange={(ev) => updateCustomText(q.id, ev.target.value)}
              placeholder={q.placeholder}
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
      </>
    );
  };

  const singleQ = questions[0];
  const singleModeLabel = singleQ.options.length > 0 ? (singleQ.multiSelect ? "多选" : "单选") : "文本回答";
  const allAnswered = answeredCount === questions.length;
  const anyCustomAllowed = questions.some((q) => q.allowCustom);

  return (
    <div className="yp-ask-card" role="region" aria-label={title}>
      <div className="yp-ask-card-header">
        <div className="yp-ask-card-title-row">
          <span className="yp-ask-card-icon" aria-hidden="true">
            <MessageCircleQuestion size={16} />
          </span>
          <span className="yp-ask-card-title">{title}</span>
          {isMultiQuestion ? (
            <span className={`yp-ask-progress-pill${allAnswered ? " is-complete" : ""}`}>
              已答 {answeredCount}/{questions.length}
            </span>
          ) : (
            <span className="yp-ask-mode-pill">{singleModeLabel}</span>
          )}
        </div>
        <span className="yp-ask-wait-pill">等待你的确认</span>
      </div>

      {isMultiQuestion ? (
        <div className="yp-ask-q-list">
          {questions.map((q, idx) => {
            const d = getDraft(q.id);
            const isItemAnswered = d.selectedOptions.length > 0 || d.customText.trim().length > 0;
            const modeLabel = q.options.length > 0 ? (q.multiSelect ? "多选" : "单选") : "文本回答";
            return (
              <div key={q.id} className={`yp-ask-q-section${isItemAnswered ? " is-answered" : ""}`}>
                <div className="yp-ask-q-head">
                  <span className="yp-ask-q-num">{idx + 1}</span>
                  <span className="yp-ask-question">{q.question}</span>
                  <span className="yp-ask-mode-pill">{modeLabel}</span>
                </div>
                {renderQuestionInputs(q)}
              </div>
            );
          })}
        </div>
      ) : (
        <>
          <div className="yp-ask-question">{singleQ.question}</div>
          {renderQuestionInputs(singleQ)}
        </>
      )}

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
            {isMultiQuestion ? `提交全部回答 (${answeredCount}/${questions.length})` : "提交回答"}
          </Button>
          <Button
            size="small"
            icon={<SkipForward size={13} />}
            disabled={submitting}
            onClick={handleSkip}
          >
            {isMultiQuestion ? "全部跳过，由模型自行决定" : "跳过，由模型自行决定"}
          </Button>
        </Space>
        {isMultiQuestion && answeredCount < questions.length ? (
          <span className="yp-ask-shortcut-hint">未填写项将由模型按推荐默认决策</span>
        ) : anyCustomAllowed ? (
          <span className="yp-ask-shortcut-hint yp-hide-narrow">Cmd/Ctrl + Enter 快速提交</span>
        ) : null}
      </div>
    </div>
  );
}
