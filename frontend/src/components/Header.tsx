import type { AppMode } from '../types'
import { LexiLogo } from './LexiLogo'
import { SealIcon } from './icons'

interface HeaderProps {
  mode: AppMode
}

const COPY = {
  assistant: {
    eyebrow: 'Assistance juridique augmentée',
    title: 'La clause, en clair.',
    subtitle:
      "Collez une clause de bail, de travail ou d'abonnement, ou déposez votre contrat en PDF : Lexi retrouve l'article demandé, l'éclaire en langage clair et retient l'essentiel.",
  },
  agent: {
    eyebrow: 'Agent juridique autonome',
    title: "L'agent analyse pour vous.",
    subtitle:
      "Confiez un contrat ou une clause à l'agent Lexi : il explore le document, repère les points clés et vous livre une analyse claire, prête à agir.",
  },
} as const

export function Header({ mode }: HeaderProps) {
  const copy = COPY[mode]
  return (
    <header className="hero">
      <div className="hero__brand">
        <LexiLogo />
        <span className="hero__badge">
          <SealIcon size={12} />
          IA · Groq
        </span>
      </div>
      <p className="hero__eyebrow">{copy.eyebrow}</p>
      <h1 className="hero__title">{copy.title}</h1>
      <p className="hero__subtitle">{copy.subtitle}</p>
      <div className="hero__rule" aria-hidden="true">
        <span className="hero__rule-line" />
        <span className="hero__rule-diamond" />
        <span className="hero__rule-line" />
      </div>
    </header>
  )
}
