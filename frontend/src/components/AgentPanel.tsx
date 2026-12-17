import { useState } from 'react'
import type { FormEvent } from 'react'
import type { DocumentItem } from '../types'
import { Alert } from './Alert'
import { QuillIcon } from './icons'

const MAX_CHARS = 1000

interface AgentPanelProps {
  loading: boolean
  error: string
  document: DocumentItem | null
  onSubmit: (message: string) => void
}

/** Saisie de la question posée à l'agent ; sa réponse s'affiche dans la colonne de droite. */
export function AgentPanel({
  loading,
  error,
  document,
  onSubmit,
}: AgentPanelProps) {
  const [message, setMessage] = useState('')

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    onSubmit(message)
  }

  return (
    <>
      <h2 className="panel__title">
        <QuillIcon size={16} />
        Demander à l’agent
      </h2>
      <p className="panel__sub">
        {document
          ? `L’agent cherche lui-même dans « ${document.filename} », lit les pages utiles et calcule les dates.`
          : 'Sans document, l’agent sait définir un terme et calculer une échéance. Sélectionnez un PDF pour qu’il cherche dedans.'}
      </p>
      <form className="searchbar" onSubmit={handleSubmit} noValidate>
        <label htmlFor="agent-question">Votre question</label>
        <div className="searchbar__row">
          <input
            id="agent-question"
            type="text"
            maxLength={MAX_CHARS}
            value={message}
            onChange={(event) => setMessage(event.target.value)}
            placeholder="Ex. : Si je donne mon préavis aujourd’hui, quand se termine le bail ?"
            disabled={loading}
          />
          <button className="btn btn--small" type="submit" disabled={loading}>
            {loading ? 'L’agent travaille…' : 'Demander'}
          </button>
        </div>
      </form>
      {error && <Alert message={error} />}
    </>
  )
}
