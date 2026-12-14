import { useState } from 'react'
import type { FormEvent } from 'react'
import { errorMessage } from '../api'
import type { AgentAnswer, DocumentItem } from '../types'
import { Alert } from './Alert'
import { QuillIcon } from './icons'

const MAX_CHARS = 1000

/** Nom lisible de chaque outil de l'agent (le LLM, lui, voit le nom technique). */
const TOOL_LABELS: Record<string, string> = {
  rechercher_dans_document: 'Recherche dans le document',
  chercher_passages: 'Recherche par le sens',
  lire_page: 'Lecture d’une page',
  lister_reperes: 'Montants, dates et durées',
  definir_terme: 'Définition d’un terme',
  calculer_echeance: 'Calcul d’une échéance',
}

function formatArguments(args: Record<string, unknown>): string {
  return Object.values(args)
    .map((value) => String(value))
    .join(' · ')
}

interface AgentPanelProps {
  document: DocumentItem | null
  onExpired: () => void
  onDone: () => void
}

/** Agent : le LLM choisit lui-même ses outils (recherche, lecture, calcul de date…). */
export function AgentPanel({ document, onExpired, onDone }: AgentPanelProps) {
  const [message, setMessage] = useState('')
  const [answer, setAnswer] = useState<AgentAnswer | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  async function handleSubmit(event: FormEvent) {
    event.preventDefault()
    const text = message.trim()
    setAnswer(null)
    if (!text) {
      setError('Écrivez votre question.')
      return
    }
    setError('')
    setLoading(true)
    try {
      const response = await fetch('/api/agent', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: text,
          document_id: document?.id ?? null,
        }),
      })
      if (response.status === 401) {
        onExpired()
        return
      }
      if (!response.ok) {
        setError(await errorMessage(response))
        return
      }
      setAnswer((await response.json()) as AgentAnswer)
    } catch {
      setError('Impossible de joindre le serveur. Vérifiez qu’il est démarré.')
    } finally {
      setLoading(false)
      onDone()
    }
  }

  return (
    <section className="panel agent" aria-label="Agent">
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
      {answer && (
        <div className="agent__answer">
          <p className="agent__reply">{answer.reponse}</p>
          {answer.etapes.length > 0 && (
            <details className="agent__steps">
              <summary>
                Outils utilisés : {answer.etapes.length} ({answer.tours} tour
                {answer.tours > 1 ? 's' : ''})
              </summary>
              <ol>
                {answer.etapes.map((step, index) => (
                  <li key={index}>
                    <strong>{TOOL_LABELS[step.outil] ?? step.outil}</strong>
                    {Object.keys(step.arguments).length > 0 && (
                      <span className="chip__page">
                        {' '}
                        {formatArguments(step.arguments)}
                      </span>
                    )}
                    <p>{step.resultat}</p>
                  </li>
                ))}
              </ol>
            </details>
          )}
        </div>
      )}
    </section>
  )
}
