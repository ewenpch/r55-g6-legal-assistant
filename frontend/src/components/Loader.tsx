import type { AppMode } from '../types'
import { LexiMark } from './LexiMark'

interface LoaderProps {
  mode?: AppMode
}

export function Loader({ mode = 'assistant' }: LoaderProps) {
  return (
    <section
      className="loader"
      aria-live="polite"
      aria-busy="true"
      aria-label="Analyse en cours"
    >
      <div className="loader__emblem" aria-hidden="true">
        <LexiMark size={40} animated />
      </div>
      <div className="loader__text">
        <p className="loader__title">Analyse en cours…</p>
        <p className="loader__hint">
          {mode === 'agent'
            ? 'L’agent cherche dans le document, lit les pages utiles et fait les calculs.'
            : 'Lexi lit la clause et la reformule en langage clair.'}
        </p>
      </div>
      <div className="loader__lines" aria-hidden="true">
        <span />
        <span />
        <span />
      </div>
    </section>
  )
}
