import type { AppMode } from '../types'
import { LexiMark } from './LexiMark'
import { LaurelIcon } from './icons'

interface EmptyStateProps {
  documentName?: string
  mode: AppMode
}

export function EmptyState({ documentName, mode }: EmptyStateProps) {
  const title =
    mode === 'agent'
      ? "L'analyse de l'agent apparaîtra ici"
      : 'Votre explication apparaîtra ici'
  const hint =
    mode === 'agent'
      ? documentName
        ? `Posez une question, par exemple « Quand se termine le préavis ? » : l'agent cherche la réponse dans ${documentName}.`
        : "Posez une question : l'agent définit un terme ou calcule une échéance. Sélectionnez un PDF pour qu'il cherche dedans."
      : documentName
        ? `Demandez par exemple « Explique la clause 3 » : Lexi la retrouve dans ${documentName}.`
        : "Collez une clause ou déposez un contrat : Lexi l'explique en langage clair."

  return (
    <section className="empty" aria-label="Aucune analyse">
      <div className="empty__emblem" aria-hidden="true">
        <LaurelIcon className="empty__laurel empty__laurel--left" size={42} />
        <LexiMark size={38} />
        <LaurelIcon className="empty__laurel empty__laurel--right" size={42} />
      </div>
      <p className="empty__title">{title}</p>
      <p className="empty__hint">{hint}</p>
    </section>
  )
}
