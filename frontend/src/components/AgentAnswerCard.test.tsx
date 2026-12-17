import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { AgentAnswerCard } from './AgentAnswerCard'

describe('trace des outils', () => {
  it('se déplie et présente deux outils dans leur ordre avec leurs paramètres nommés', () => {
    render(
      <AgentAnswerCard
        answer={{
          reponse: 'Le préavis finit le 17 mars.',
          tours: 3,
          etapes: [
            {
              outil: 'lire_page',
              arguments: { numero: 2 },
              resultat: 'Préavis de trois mois.',
            },
            {
              outil: 'calculer_echeance',
              arguments: {
                date_depart: '17/12/2026',
                nombre: 3,
                unite: 'mois',
              },
              resultat: '17/03/2027',
            },
          ],
        }}
      />,
    )
    const summary = screen.getByText('Outils utilisés : 2 (3 tours)')
    const details = summary.closest('details')!
    expect(details).not.toHaveAttribute('open')
    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
    const steps = within(details).getAllByRole('listitem')
    expect(steps[0]).toHaveTextContent('Lecture d’une page')
    expect(steps[0]).toHaveTextContent('lire_page')
    expect(steps[0]).toHaveTextContent('numero : 2')
    expect(steps[1]).toHaveTextContent('date_depart : 17/12/2026')
    expect(steps[1]).toHaveTextContent('nombre : 3')
    expect(steps[1]).toHaveTextContent('unite : mois')
    expect(steps[1]).toHaveTextContent('17/03/2027')
    fireEvent.click(summary)
    expect(details).not.toHaveAttribute('open')
  })

  it('indique une réponse sans outil sans créer de trace vide', () => {
    const { container } = render(
      <AgentAnswerCard
        answer={{
          reponse: 'Bonjour.',
          tours: 1,
          etapes: [],
        }}
      />,
    )
    expect(screen.getByText('Réponse sans appel d’outil.')).toBeInTheDocument()
    expect(container.querySelector('details')).toBeNull()
  })

  it('affiche un outil inconnu et son erreur comme du texte', () => {
    const { container } = render(
      <AgentAnswerCard
        answer={{
          reponse: 'Impossible de terminer.',
          tours: 2,
          etapes: [
            {
              outil: 'nouvel_outil',
              arguments: {},
              resultat: 'Erreur : <script>alert(1)</script>',
            },
          ],
        }}
      />,
    )
    expect(screen.getByText('Aucun paramètre')).toBeInTheDocument()
    expect(screen.getByText(/Erreur : <script>/)).toBeInTheDocument()
    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('code')).toHaveTextContent('nouvel_outil')
  })
})
