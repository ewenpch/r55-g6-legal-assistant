import { useCallback, useState } from 'react'
import { useDocuments } from '../hooks/useDocuments'
import { useAgent } from '../hooks/useAgent'
import { useExplainClause } from '../hooks/useExplainClause'
import { AgentAnswerCard } from './AgentAnswerCard'
import { AgentPanel } from './AgentPanel'
import { AnswerCard } from './AnswerCard'
import { ClauseForm } from './ClauseForm'
import { DocumentsPanel } from './DocumentsPanel'
import { DocumentTools } from './DocumentTools'
import { EmptyState } from './EmptyState'
import { HistoryPanel } from './HistoryPanel'
import { JusticeGavel } from './JusticeGavel'
import { Loader } from './Loader'
import { LogsPanel } from './LogsPanel'
import type { AppMode } from '../types'

interface WorkspaceProps {
  onExpired: () => void
  mode: AppMode
}

/** Espace de travail d'un utilisateur connecté : documents, question, résultat, suivi. */
export function Workspace({ onExpired, mode }: WorkspaceProps) {
  const docs = useDocuments()
  const [refresh, setRefresh] = useState(0)
  const onDone = useCallback(() => setRefresh((n) => n + 1), [])
  const { answer, error, loading, explain } = useExplainClause({
    documentId: docs.selected?.id,
    onExpired,
    onDone,
  })
  const agent = useAgent({ documentId: docs.selected?.id, onExpired, onDone })
  const isAgent = mode === 'agent'
  const busy = isAgent ? agent.loading : loading
  const answered = isAgent ? agent.answer !== null : answer !== null

  return (
    <>
      <main className="app__main">
        <div className="app__side">
          {/* Les deux saisies restent montées : chaque mode garde sa question en cours. */}
          <section
            className="panel"
            aria-label="Saisie de la clause"
            hidden={isAgent}
          >
            <ClauseForm
              loading={loading}
              error={error}
              document={docs.selected}
              onSubmit={explain}
            />
          </section>
          <section
            className="panel agent"
            aria-label="Question à l’agent"
            hidden={!isAgent}
          >
            <AgentPanel
              loading={agent.loading}
              error={agent.error}
              document={docs.selected}
              onSubmit={agent.ask}
            />
          </section>
          <DocumentsPanel
            documents={docs.documents}
            selectedId={docs.selected?.id ?? null}
            error={docs.error}
            uploading={docs.uploading}
            onUpload={docs.upload}
            onSelect={docs.setSelected}
            onRemove={docs.remove}
          />
        </div>
        <div className="app__result" aria-live="polite">
          <JusticeGavel active={answered} />
          {busy ? (
            <Loader mode={mode} />
          ) : isAgent && agent.answer ? (
            <AgentAnswerCard answer={agent.answer} />
          ) : !isAgent && answer ? (
            <AnswerCard answer={answer} />
          ) : (
            <EmptyState documentName={docs.selected?.filename} mode={mode} />
          )}
        </div>
      </main>
      <div className="app__extra">
        {docs.selected && (
          <DocumentTools key={docs.selected.id} document={docs.selected} />
        )}
        <HistoryPanel refreshKey={refresh} onExpired={onExpired} />
        <LogsPanel refreshKey={refresh} />
      </div>
    </>
  )
}
