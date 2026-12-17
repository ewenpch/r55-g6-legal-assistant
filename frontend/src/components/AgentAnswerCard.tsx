import type { AgentAnswer } from '../types'
import { splitIntoBlocks } from '../lib/text'
import { Highlighted } from './Highlighted'
import { SealIcon } from './icons'
import { LegalNotice } from './LegalNotice'

/** Nom lisible de chaque outil de l'agent (le LLM, lui, voit le nom technique). */
const TOOL_LABELS: Record<string, string> = {
  rechercher_dans_document: 'Recherche dans le document',
  chercher_passages: 'Recherche par le sens',
  lire_page: 'Lecture d’une page',
  lister_reperes: 'Montants, dates et durées',
  definir_terme: 'Définition d’un terme',
  calculer_echeance: 'Calcul d’une échéance',
}

const ACCENTS = ['gold', 'blue', 'seal'] as const

function formatArguments(args: Record<string, unknown>): string {
  return Object.values(args)
    .map((value) => String(value))
    .join(' · ')
}

interface AgentAnswerCardProps {
  answer: AgentAnswer
}

export function AgentAnswerCard({ answer }: AgentAnswerCardProps) {
  const blocks = splitIntoBlocks(answer.reponse)

  return (
    <section className="answer" aria-label="Réponse de l’agent">
      <header className="answer__head">
        <span className="answer__seal" aria-hidden="true">
          <SealIcon size={17} />
        </span>
        <h2>Réponse de l’agent</h2>
        <span className="answer__tag">Lexi · Agent</span>
      </header>

      <div className="answer__explain answer__explain--agent">
        {blocks.map((block, index) => (
          <p
            className={`answer__sentence answer__sentence--${ACCENTS[index % ACCENTS.length]}`}
            key={`${index}-${block.slice(0, 24)}`}
            style={{ animationDelay: `${index * 90}ms` }}
          >
            <Highlighted text={block} />
          </p>
        ))}
      </div>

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

      <LegalNotice />
    </section>
  )
}
