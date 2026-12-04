/**
 * CeramicA2UIRenderer — Google A2UI v1.0 flat adjacency-list + independent Data Model renderer.
 *
 * Covers Basic Catalog: Column, Row, Card, Text, Image, Tabs, Button, TextField, CheckBox,
 * ChoicePicker, Slider, Modal, Divider.
 * Covers Custom Catalog: QuoteCardPreview, StatusMetric.
 *
 * Visually locked to the 14 Ceramic Studio UI CSS tokens (zero drop shadows, tinted borders,
 * diagonal asymmetric corners) so dynamic surfaces stay 100% unified across all 13 themes.
 */

import React, { useMemo, useState } from 'react';

export interface A2UIBoundValue {
  literalString?: string;
  literalNumber?: number;
  literalBoolean?: boolean;
  path?: string;
}

export interface A2UIComponentNode {
  id: string;
  component: Record<string, Record<string, unknown>>;
}

export interface A2UISurfaceSpec {
  version?: string;
  surfaceId: string;
  rootId: string;
  components: A2UIComponentNode[];
  dataModel: Record<string, unknown>;
}

export interface A2UIActionEvent {
  name: string;
  context: Record<string, unknown>;
  dataModel: Record<string, unknown>;
}

interface CeramicA2UIRendererProps {
  spec: A2UISurfaceSpec;
  dataModel: Record<string, unknown>;
  onDataModelChange: (nextModel: Record<string, unknown>) => void;
  onAction?: (event: A2UIActionEvent) => void;
  busy?: boolean;
}

function getByPointer(model: Record<string, unknown>, pointer: string): unknown {
  const parts = pointer.replace(/^\//, '').split('/').filter(Boolean);
  let cur: unknown = model;
  for (const part of parts) {
    if (cur && typeof cur === 'object' && part in (cur as Record<string, unknown>)) {
      cur = (cur as Record<string, unknown>)[part];
    } else {
      return undefined;
    }
  }
  return cur;
}

function setByPointer(
  model: Record<string, unknown>,
  pointer: string,
  value: unknown,
): Record<string, unknown> {
  const parts = pointer.replace(/^\//, '').split('/').filter(Boolean);
  if (parts.length === 0) return model;
  const clone: Record<string, unknown> = structuredClone(model);
  let cur: Record<string, unknown> = clone;
  for (let i = 0; i < parts.length - 1; i++) {
    const key = parts[i];
    if (!cur[key] || typeof cur[key] !== 'object') {
      cur[key] = {};
    }
    cur = cur[key] as Record<string, unknown>;
  }
  cur[parts[parts.length - 1]] = value;
  return clone;
}

function resolveValue(
  bound: unknown,
  model: Record<string, unknown>,
  fallback: unknown = '',
): unknown {
  if (bound === null || bound === undefined) return fallback;
  if (typeof bound !== 'object') return bound;
  const bv = bound as A2UIBoundValue;
  if (typeof bv.path === 'string') {
    const found = getByPointer(model, bv.path);
    if (found !== undefined) return found;
  }
  if (bv.literalString !== undefined) return bv.literalString;
  if (bv.literalNumber !== undefined) return bv.literalNumber;
  if (bv.literalBoolean !== undefined) return bv.literalBoolean;
  return fallback;
}

function extractChildIds(childrenProp: unknown): string[] {
  if (!childrenProp) return [];
  if (Array.isArray(childrenProp)) return childrenProp.map(String);
  if (typeof childrenProp === 'object' && 'explicitList' in (childrenProp as Record<string, unknown>)) {
    const list = (childrenProp as { explicitList?: unknown[] }).explicitList;
    return Array.isArray(list) ? list.map(String) : [];
  }
  return [];
}

export const CeramicA2UIRenderer: React.FC<CeramicA2UIRendererProps> = ({
  spec,
  dataModel,
  onDataModelChange,
  onAction,
  busy = false,
}) => {
  const [tabState, setTabState] = useState<Record<string, number>>({});
  const [modalOpenState, setModalOpenState] = useState<Record<string, boolean>>({});

  const nodeMap = useMemo(() => {
    const map = new Map<string, A2UIComponentNode>();
    for (const item of spec.components) {
      map.set(item.id, item);
    }
    return map;
  }, [spec.components]);

  const updatePath = (bound: unknown, nextVal: unknown) => {
    if (bound && typeof bound === 'object' && typeof (bound as A2UIBoundValue).path === 'string') {
      const path = (bound as A2UIBoundValue).path as string;
      onDataModelChange(setByPointer(dataModel, path, nextVal));
    }
  };

  const renderNode = (id: string, visited = new Set<string>()): React.ReactNode => {
    if (visited.has(id)) return null;
    const node = nodeMap.get(id);
    if (!node) return null;

    const entries = Object.entries(node.component);
    if (entries.length === 0) return null;
    const [typeName, props] = entries[0];
    const nextVisited = new Set(visited);
    nextVisited.add(id);

    switch (typeName) {
      case 'Column': {
        const kids = extractChildIds(props.children);
        return (
          <div key={id} className="a2ui-col">
            {kids.map((kid) => renderNode(kid, nextVisited))}
          </div>
        );
      }

      case 'Row': {
        const kids = extractChildIds(props.children);
        return (
          <div key={id} className="a2ui-row">
            {kids.map((kid) => renderNode(kid, nextVisited))}
          </div>
        );
      }

      case 'Card': {
        const childId = typeof props.child === 'string' ? props.child : '';
        return (
          <div key={id} className="c-card">
            {childId ? renderNode(childId, nextVisited) : null}
          </div>
        );
      }

      case 'Text': {
        const text = String(resolveValue(props.text, dataModel, ''));
        const usage = String(props.usageHint || 'body');
        if (usage === 'h1' || usage === 'h2' || usage === 'h3') {
          return (
            <div key={id} style={{ fontWeight: 700, fontSize: usage === 'h1' ? 20 : 16, color: 'var(--ink-deep)' }}>
              {text}
            </div>
          );
        }
        if (usage === 'caption') {
          return (
            <span key={id} style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
              {text}
            </span>
          );
        }
        return <span key={id}>{text}</span>;
      }

      case 'Image': {
        const url = String(resolveValue(props.url, dataModel, ''));
        const alt = String(resolveValue(props.alt, dataModel, ''));
        return (
          <div key={id} className="a2ui-image-frame">
            {url ? <img src={url} alt={alt} /> : <span style={{ color: 'var(--ink-muted)' }}>暂无预览</span>}
          </div>
        );
      }

      case 'Tabs': {
        const items = Array.isArray(props.tabItems)
          ? (props.tabItems as Array<{ title?: unknown; child?: string }>)
          : [];
        const activeIdx = tabState[id] ?? 0;
        const activeItem = items[activeIdx];
        return (
          <div key={id} className="a2ui-col">
            <div className="toolbar" style={{ marginBottom: 4 }}>
              {items.map((item, idx) => (
                <button
                  key={`${id}-tab-${idx}`}
                  type="button"
                  className={`c-btn-chip ${idx === activeIdx ? 'active' : ''}`}
                  onClick={() => setTabState((prev) => ({ ...prev, [id]: idx }))}
                >
                  {String(resolveValue(item.title, dataModel, `Tab ${idx + 1}`))}
                </button>
              ))}
            </div>
            {activeItem?.child ? renderNode(activeItem.child, nextVisited) : null}
          </div>
        );
      }

      case 'Button': {
        const childId = typeof props.child === 'string' ? props.child : '';
        const primary = Boolean(props.primary);
        const actionSpec = (props.action || {}) as { name?: string; context?: Record<string, unknown> };
        return (
          <button
            key={id}
            type="button"
            disabled={busy}
            className={primary ? 'c-btn-cta' : 'c-btn-chip'}
            onClick={() => {
              if (actionSpec.name && onAction) {
                onAction({
                  name: actionSpec.name,
                  context: actionSpec.context || {},
                  dataModel,
                });
              }
            }}
          >
            {childId ? renderNode(childId, nextVisited) : String(actionSpec.name || '确认')}
          </button>
        );
      }

      case 'TextField': {
        const label = String(resolveValue(props.label, dataModel, ''));
        const val = String(resolveValue(props.text, dataModel, ''));
        const placeholder = String(resolveValue(props.placeholder, dataModel, ''));
        const fieldType = String(props.textFieldType || 'shortText');
        return (
          <div key={id}>
            {label ? <label className="c-label">{label}</label> : null}
            {fieldType === 'longText' ? (
              <textarea
                className="c-textarea"
                rows={3}
                value={val}
                placeholder={placeholder}
                onChange={(e) => updatePath(props.text, e.target.value)}
              />
            ) : (
              <input
                className="c-input"
                type={fieldType === 'number' ? 'number' : 'text'}
                value={val}
                placeholder={placeholder}
                onChange={(e) => updatePath(props.text, e.target.value)}
              />
            )}
          </div>
        );
      }

      case 'CheckBox': {
        const label = String(resolveValue(props.label, dataModel, ''));
        const checked = Boolean(resolveValue(props.value, dataModel, false));
        return (
          <label key={id} className="a2ui-checkbox">
            <input
              type="checkbox"
              checked={checked}
              onChange={(e) => updatePath(props.value, e.target.checked)}
            />
            <span>{label}</span>
          </label>
        );
      }

      case 'ChoicePicker': {
        const label = String(resolveValue(props.label, dataModel, ''));
        const current = String(resolveValue(props.selections, dataModel, ''));
        const allowCustom = Boolean(props.allowCustom);
        const options = Array.isArray(props.options)
          ? (props.options as Array<{ label?: unknown; value?: string }>)
          : [];
        const hasCurrent = options.some((o) => String(o.value ?? '') === current);
        return (
          <div key={id}>
            {label ? <label className="c-label">{label}</label> : null}
            <div style={{ display: 'flex', gap: 8 }}>
              <select
                className="c-select"
                value={hasCurrent ? current : options[0]?.value ?? ''}
                onChange={(e) => updatePath(props.selections, e.target.value)}
              >
                {options.map((opt, idx) => (
                  <option key={`${id}-opt-${idx}`} value={String(opt.value ?? '')}>
                    {String(resolveValue(opt.label, dataModel, opt.value ?? ''))}
                  </option>
                ))}
              </select>
              {allowCustom ? (
                <input
                  className="c-input"
                  style={{ maxWidth: 130 }}
                  value={current}
                  placeholder="账号"
                  onChange={(e) => updatePath(props.selections, e.target.value)}
                />
              ) : null}
            </div>
          </div>
        );
      }

      case 'Slider': {
        const label = String(resolveValue(props.label, dataModel, ''));
        const minVal = Number(props.minValue ?? 0);
        const maxVal = Number(props.maxValue ?? 100);
        const step = Number(props.step ?? 1);
        const raw = Number(resolveValue(props.value, dataModel, minVal));
        const val = Number.isFinite(raw) ? raw : minVal;
        return (
          <div key={id} className="a2ui-slider-wrap">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span className="c-label" style={{ marginBottom: 0 }}>
                {label}
              </span>
              <span className="c-badge brand tabular">{val}</span>
            </div>
            <input
              type="range"
              min={minVal}
              max={maxVal}
              step={step}
              value={val}
              onChange={(e) => updatePath(props.value, step < 1 ? parseFloat(e.target.value) : parseInt(e.target.value, 10))}
            />
          </div>
        );
      }

      case 'Modal': {
        const triggerId = typeof props.entryPointChild === 'string' ? props.entryPointChild : '';
        const contentId = typeof props.contentChild === 'string' ? props.contentChild : '';
        const isOpen = Boolean(modalOpenState[id]);
        return (
          <div key={id}>
            <div onClick={() => setModalOpenState((prev) => ({ ...prev, [id]: true }))}>
              {triggerId ? renderNode(triggerId, nextVisited) : null}
            </div>
            {isOpen ? (
              <div
                className="modal-backdrop"
                onClick={() => setModalOpenState((prev) => ({ ...prev, [id]: false }))}
              >
                <div className="modal-card compact" onClick={(e) => e.stopPropagation()}>
                  {contentId ? renderNode(contentId, nextVisited) : null}
                </div>
              </div>
            ) : null}
          </div>
        );
      }

      case 'Divider':
        return <hr key={id} className="a2ui-divider" />;

      // Custom Catalog: StatusMetric
      case 'StatusMetric': {
        const label = String(resolveValue(props.label, dataModel, ''));
        const val = String(resolveValue(props.value, dataModel, '—'));
        const tone = String(props.tone || '');
        return (
          <div key={id} className="metric-card">
            <div className="metric-label">{label}</div>
            <div className={`metric-value ${tone}`}>{val}</div>
          </div>
        );
      }

      // Custom Catalog: QuoteCardPreview
      case 'QuoteCardPreview': {
        const seq = String(resolveValue(props.seq, dataModel, ''));
        const sender = String(resolveValue(props.senderName, dataModel, ''));
        const content = String(resolveValue(props.content, dataModel, ''));
        const imgUrl = String(resolveValue(props.imageUrl, dataModel, ''));
        return (
          <div key={id} className="c-section">
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
              <strong style={{ color: 'var(--ink-deep)' }}>{sender}</strong>
              {seq ? <span className="c-badge brand">#{seq}</span> : null}
            </div>
            {imgUrl ? (
              <div className="a2ui-image-frame" style={{ minHeight: 140 }}>
                <img src={imgUrl} alt={sender} />
              </div>
            ) : (
              <div style={{ color: 'var(--ink)' }}>{content}</div>
            )}
          </div>
        );
      }

      default:
        return null;
    }
  };

  return <>{renderNode(spec.rootId)}</>;
};
