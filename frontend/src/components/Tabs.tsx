import { useRef, type KeyboardEvent, type ReactNode } from "react";

export interface TabDefinition {
  id: string;
  label: string;
  count?: string | number;
  content: ReactNode;
}

interface TabsProps {
  idPrefix: string;
  ariaLabel: string;
  tabs: TabDefinition[];
  activeId: string;
  onChange: (id: string) => void;
  keepMounted?: boolean;
}

export function Tabs({
  idPrefix,
  ariaLabel,
  tabs,
  activeId,
  onChange,
  keepMounted = false,
}: TabsProps) {
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const activeTab = tabs.find((tab) => tab.id === activeId) ?? tabs[0];

  if (!activeTab) {
    return null;
  }

  const focusTab = (index: number) => {
    const clamped = ((index % tabs.length) + tabs.length) % tabs.length;
    const target = tabs[clamped];
    if (target) {
      tabRefs.current[target.id]?.focus();
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>, tabId: string) => {
    const currentIndex = tabs.findIndex((tab) => tab.id === tabId);
    switch (event.key) {
      case "ArrowRight":
      case "ArrowDown":
        event.preventDefault();
        focusTab(currentIndex + 1);
        break;
      case "ArrowLeft":
      case "ArrowUp":
        event.preventDefault();
        focusTab(currentIndex - 1);
        break;
      case "Home":
        event.preventDefault();
        focusTab(0);
        break;
      case "End":
        event.preventDefault();
        focusTab(tabs.length - 1);
        break;
      case "Enter":
      case " ":
        event.preventDefault();
        onChange(tabId);
        break;
      default:
        break;
    }
  };

  return (
    <div className="tabs">
      <div className="tab-list" role="tablist" aria-label={ariaLabel}>
        {tabs.map((tab) => {
          const selected = tab.id === activeTab.id;
          return (
            <button
              key={tab.id}
              ref={(node) => {
                tabRefs.current[tab.id] = node;
              }}
              type="button"
              role="tab"
              id={`${idPrefix}-tab-${tab.id}`}
              className="tab"
              aria-selected={selected}
              aria-controls={`${idPrefix}-panel-${tab.id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => onChange(tab.id)}
              onKeyDown={(event) => handleKeyDown(event, tab.id)}
            >
              <span>{tab.label}</span>
              {tab.count !== undefined ? <span className="mono small">({tab.count})</span> : null}
            </button>
          );
        })}
      </div>
      {keepMounted ? (
        tabs.map((tab) => (
          <div
            key={tab.id}
            id={`${idPrefix}-panel-${tab.id}`}
            className="tab-panel"
            role="tabpanel"
            aria-labelledby={`${idPrefix}-tab-${tab.id}`}
            tabIndex={0}
            hidden={!selectedActive(tab.id, activeTab.id)}
          >
            {tab.content}
          </div>
        ))
      ) : (
        <div
          key={activeTab.id}
          id={`${idPrefix}-panel-${activeTab.id}`}
          className="tab-panel"
          role="tabpanel"
          aria-labelledby={`${idPrefix}-tab-${activeTab.id}`}
          tabIndex={0}
        >
          {activeTab.content}
        </div>
      )}
    </div>
  );
}

function selectedActive(tabId: string, activeId: string): boolean {
  return tabId === activeId;
}
