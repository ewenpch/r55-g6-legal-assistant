import { useCallback, useState } from 'react'
import { errorMessage } from '../api'
import type { AgentAnswer } from '../types'

interface AgentState {
  answer: AgentAnswer | null
  error: string
  loading: boolean
}

const EMPTY_STATE: AgentState = { answer: null, error: '', loading: false }

interface Options {
  /** Document dans lequel l'agent peut chercher. */
  documentId?: number | null
  /** Appelé quand la session a expiré (401). */
  onExpired: () => void
  /** Appelé après chaque appel (succès ou échec) pour recharger historique et journal. */
  onDone: () => void
}

/** Question posée à l'agent : le LLM choisit lui-même ses outils (recherche, lecture, calcul…). */
export function useAgent({ documentId, onExpired, onDone }: Options) {
  const [state, setState] = useState<AgentState>(EMPTY_STATE)

  const ask = useCallback(
    async (rawMessage: string) => {
      const message = rawMessage.trim()
      if (!message) {
        setState({
          answer: null,
          error: 'Écrivez votre question.',
          loading: false,
        })
        return
      }

      setState({ answer: null, error: '', loading: true })
      try {
        const response = await fetch('/api/agent', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message, document_id: documentId ?? null }),
        })
        if (response.status === 401) {
          setState(EMPTY_STATE)
          onExpired()
          return
        }
        if (!response.ok) {
          setState({
            answer: null,
            error: await errorMessage(response),
            loading: false,
          })
          return
        }
        setState({
          answer: (await response.json()) as AgentAnswer,
          error: '',
          loading: false,
        })
      } catch {
        setState({
          answer: null,
          error:
            'Impossible de joindre le serveur. Vérifiez qu’il est démarré.',
          loading: false,
        })
      } finally {
        onDone()
      }
    },
    [documentId, onExpired, onDone],
  )

  return { ...state, ask }
}
