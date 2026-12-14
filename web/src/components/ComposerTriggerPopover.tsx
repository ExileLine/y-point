import { AtSign, Bot, Check, Database, Plus, Settings2, Slash, Sparkles, Wrench } from "lucide-react";
import { useEffect, useRef } from "react";

import type { MentionableAgentItem, PromptTemplateItem } from "../api";

export interface ComposerTriggerState {
  kind: "mention" | "slash";
  query: string;
  start: number;
  end: number;
}

const MENTION_BOUNDARY_RE = /[\s，。！？、；：（【《([{]/;

/**
 * 识别光标前的 @（子 Agent 点名）或行首 /（快捷 Prompt 模板）触发词。
 * - `/` 仅在输入框起始位置触发且不含空格与第二个 `/`，避免对 URL 或路径误触发；
 * - `@` 仅在行首或空白/中文标点后触发且不含空白，避免对邮箱地址误触发。
 */
export function detectComposerTrigger(text: string, caretPos: number): ComposerTriggerState | null {
  const safeCaret = Math.max(0, Math.min(caretPos, text.length));
  const before = text.slice(0, safeCaret);

  // 1. 行首斜杠命令（/command）
  const slashMatch = before.match(/^\/([^\s/]*)$/);
  if (slashMatch) {
    return {
      kind: "slash",
      query: slashMatch[1] || "",
      start: 0,
      end: safeCaret,
    };
  }

  // 2. 任意词首 @ 点名
  const atIdx = before.lastIndexOf("@");
  if (atIdx >= 0) {
    const query = before.slice(atIdx + 1);
    if (!/\s/.test(query)) {
      const charBefore = atIdx > 0 ? before[atIdx - 1] : "";
      if (atIdx === 0 || MENTION_BOUNDARY_RE.test(charBefore)) {
        return {
          kind: "mention",
          query,
          start: atIdx,
          end: safeCaret,
        };
      }
    }
  }

  return null;
}

const THINKING_LABEL: Record<string, string> = {
  enabled: "深度思考",
  auto: "自动思考",
  disabled: "关闭思考",
};

interface ComposerTriggerPopoverProps {
  trigger: ComposerTriggerState;
  mentionItems: MentionableAgentItem[];
  selectedSubagentUids: string[];
  templateItems: PromptTemplateItem[];
  activeIndex: number;
  onHoverIndex: (idx: number) => void;
  onSelectAgent: (agent: MentionableAgentItem) => void;
  onSelectTemplate: (template: PromptTemplateItem) => void;
  onOpenTemplateManager: (startInCreate: boolean) => void;
}

export function ComposerTriggerPopover({
  trigger,
  mentionItems,
  selectedSubagentUids,
  templateItems,
  activeIndex,
  onHoverIndex,
  onSelectAgent,
  onSelectTemplate,
  onOpenTemplateManager,
}: ComposerTriggerPopoverProps) {
  const listRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const container = listRef.current;
    if (!container) return;
    const activeEl = container.querySelector<HTMLElement>(".yp-trigger-item.is-active");
    if (activeEl) {
      activeEl.scrollIntoView({ block: "nearest" });
    }
  }, [activeIndex, trigger.kind, trigger.query]);

  if (trigger.kind === "mention") {
    return (
      <div
        className="yp-trigger-popover"
        role="listbox"
        aria-label="点名协同子 Agent"
        onMouseDown={(e) => e.preventDefault()}
      >
        <div className="yp-trigger-header">
          <span className="yp-trigger-header-title">
            <AtSign size={13} />
            <span>点名协同子 Agent</span>
          </span>
          <span className="yp-trigger-header-hint">↑↓ 选择 · Enter 确认 · Esc 关闭</span>
        </div>

        <div ref={listRef} className="yp-trigger-list">
          {mentionItems.length === 0 ? (
            <div className="yp-trigger-empty">
              {trigger.query ? `未找到匹配「${trigger.query}」的可用子 Agent` : "暂无可供点名协同的子 Agent"}
            </div>
          ) : (
            mentionItems.map((agent, idx) => {
              const isSelected = selectedSubagentUids.includes(agent.agent_uid);
              const caps = agent.capabilities_summary || { tools: [], skills: [], knowledge_bases: [] };
              const toolCount = caps.tools?.length || 0;
              const skillCount = caps.skills?.length || 0;
              const kbCount = caps.knowledge_bases?.length || 0;
              const hasAnyCap = toolCount + skillCount + kbCount > 0;
              return (
                <button
                  key={agent.agent_uid}
                  type="button"
                  role="option"
                  aria-selected={idx === activeIndex}
                  className={`yp-trigger-item${idx === activeIndex ? " is-active" : ""}`}
                  onMouseEnter={() => onHoverIndex(idx)}
                  onClick={() => onSelectAgent(agent)}
                >
                  <div className="yp-trigger-item-main">
                    <div className="yp-trigger-item-head">
                      <span className="yp-trigger-item-title">
                        <Bot size={13} />
                        <span>{agent.name}</span>
                      </span>
                      <span className="yp-trigger-code yp-mono">@{agent.code}</span>
                      {isSelected ? (
                        <span className="yp-trigger-pill is-selected">
                          <Check size={11} />
                          <span>已点名</span>
                        </span>
                      ) : null}
                    </div>
                    <div className="yp-trigger-item-desc">
                      {agent.delegation_description || "专业协同子 Agent"}
                    </div>
                    <div className="yp-trigger-item-meta">
                      {(agent.tags || []).slice(0, 3).map((tag) => (
                        <span key={tag} className="yp-trigger-pill">
                          {tag}
                        </span>
                      ))}
                      {toolCount > 0 ? (
                        <span className="yp-trigger-pill is-cap">
                          <Wrench size={10} />
                          <span>工具 {toolCount}</span>
                        </span>
                      ) : null}
                      {skillCount > 0 ? (
                        <span className="yp-trigger-pill is-cap">
                          <Sparkles size={10} />
                          <span>技能 {skillCount}</span>
                        </span>
                      ) : null}
                      {kbCount > 0 ? (
                        <span className="yp-trigger-pill is-cap">
                          <Database size={10} />
                          <span>知识库 {kbCount}</span>
                        </span>
                      ) : null}
                      {!hasAnyCap ? <span className="yp-trigger-pill">纯语言分析</span> : null}
                    </div>
                  </div>
                </button>
              );
            })
          )}
        </div>
      </div>
    );
  }

  return (
    <div
      className="yp-trigger-popover"
      role="listbox"
      aria-label="快捷 Prompt 模板"
      onMouseDown={(e) => e.preventDefault()}
    >
      <div className="yp-trigger-header">
        <span className="yp-trigger-header-title">
          <Slash size={13} />
          <span>快捷 Prompt 模板</span>
        </span>
        <span className="yp-trigger-header-hint">↑↓ 选择 · Enter 套用 · Esc 关闭</span>
      </div>

      <div ref={listRef} className="yp-trigger-list">
        {templateItems.length === 0 ? (
          <div className="yp-trigger-empty">
            {trigger.query ? `未找到匹配「/${trigger.query}」的模板` : "暂无可用快捷模板"}
          </div>
        ) : (
          templateItems.map((tpl, idx) => {
            const presetAgents = tpl.default_subagent_uids?.length || 0;
            const thinkingText = tpl.default_thinking_mode ? THINKING_LABEL[tpl.default_thinking_mode] : "";
            return (
              <button
                key={tpl.template_uid}
                type="button"
                role="option"
                aria-selected={idx === activeIndex}
                className={`yp-trigger-item${idx === activeIndex ? " is-active" : ""}`}
                onMouseEnter={() => onHoverIndex(idx)}
                onClick={() => onSelectTemplate(tpl)}
              >
                <div className="yp-trigger-item-main">
                  <div className="yp-trigger-item-head">
                    <span className="yp-trigger-cmd yp-mono">/{tpl.command}</span>
                    <span className="yp-trigger-item-title">{tpl.name}</span>
                    <span className="yp-trigger-pill">{tpl.category || "通用"}</span>
                    <span className={`yp-trigger-pill${tpl.is_shared ? " is-shared" : ""}`}>
                      {tpl.is_shared ? "共享" : "私有"}
                    </span>
                    {presetAgents > 0 ? (
                      <span className="yp-trigger-pill is-cap">@{presetAgents} Agent</span>
                    ) : null}
                    {thinkingText ? <span className="yp-trigger-pill is-cap">{thinkingText}</span> : null}
                  </div>
                  {tpl.description ? <div className="yp-trigger-item-desc">{tpl.description}</div> : null}
                </div>
              </button>
            );
          })
        )}
      </div>

      <div className="yp-trigger-footer">
        <button
          type="button"
          className="yp-trigger-footer-btn"
          onClick={() => onOpenTemplateManager(true)}
        >
          <Plus size={13} />
          <span>新建模板</span>
        </button>
        <button
          type="button"
          className="yp-trigger-footer-btn"
          onClick={() => onOpenTemplateManager(false)}
        >
          <Settings2 size={13} />
          <span>管理全部模板</span>
        </button>
      </div>
    </div>
  );
}
