import { useId, useRef } from 'react'
import type { KeyboardEvent, ReactNode } from 'react'

export interface TabDef {
  id: string
  label: string
  content: ReactNode
}

interface TabsProps {
  tabs: TabDef[]
  active: string
  onChange: (id: string) => void
}

/**
 * Accessible tabbed sections (WAI-ARIA Tabs pattern): roving tabindex, arrow
 * key / Home / End navigation, and only the active panel renders its content
 * so switching tabs doesn't pay for the others' work.
 */
export function Tabs({ tabs, active, onChange }: TabsProps) {
  const baseId = useId()
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({})

  const activeIndex = Math.max(0, tabs.findIndex((tab) => tab.id === active))

  const focusTab = (index: number) => {
    const tab = tabs[index]
    onChange(tab.id)
    tabRefs.current[tab.id]?.focus()
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    switch (event.key) {
      case 'ArrowRight':
        event.preventDefault()
        focusTab((activeIndex + 1) % tabs.length)
        break
      case 'ArrowLeft':
        event.preventDefault()
        focusTab((activeIndex - 1 + tabs.length) % tabs.length)
        break
      case 'Home':
        event.preventDefault()
        focusTab(0)
        break
      case 'End':
        event.preventDefault()
        focusTab(tabs.length - 1)
        break
      default:
        break
    }
  }

  return (
    <div className="tabs">
      <div className="tabs__list" role="tablist" aria-label="Dashboard sections" onKeyDown={handleKeyDown}>
        {tabs.map((tab) => {
          const selected = tab.id === active
          return (
            <button
              key={tab.id}
              ref={(el) => {
                tabRefs.current[tab.id] = el
              }}
              type="button"
              role="tab"
              id={`${baseId}-tab-${tab.id}`}
              aria-controls={`${baseId}-panel-${tab.id}`}
              aria-selected={selected}
              tabIndex={selected ? 0 : -1}
              className={selected ? 'tabs__tab tabs__tab--active' : 'tabs__tab'}
              onClick={() => onChange(tab.id)}
            >
              {tab.label}
            </button>
          )
        })}
      </div>
      {tabs.map((tab) => (
        <div
          key={tab.id}
          role="tabpanel"
          id={`${baseId}-panel-${tab.id}`}
          aria-labelledby={`${baseId}-tab-${tab.id}`}
          hidden={tab.id !== active}
          tabIndex={0}
        >
          {tab.id === active ? tab.content : null}
        </div>
      ))}
    </div>
  )
}
