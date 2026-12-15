import type { AppMode } from '../types'

interface ModeLeverProps {
  mode: AppMode
  onChange: (mode: AppMode) => void
}

export function ModeLever({ mode, onChange }: ModeLeverProps) {
  const isAgent = mode === 'agent'

  function toggle() {
    onChange(isAgent ? 'assistant' : 'agent')
  }

  return (
    <div className="mode-lever">
      <span className={`mode-lever__label${!isAgent ? ' is-active' : ''}`}>
        Assistant
      </span>
      <button
        type="button"
        role="switch"
        aria-checked={isAgent}
        aria-label="Mode agent"
        className={`mode-lever__track${isAgent ? ' is-agent' : ''}`}
        onClick={toggle}
        title={isAgent ? "Passer en mode assistant" : 'Passer en mode agent'}
      >
        <span className="mode-lever__thumb" />
      </button>
      <span className={`mode-lever__label${isAgent ? ' is-active' : ''}`}>
        Agent
      </span>
    </div>
  )
}
