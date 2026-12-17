# Tests du bonus : trace des outils

Ce fichier décrit uniquement le bonus de trace ; il ne remplace pas les six
scénarios fonctionnels requis pour l'ensemble du projet Agent.

| Scénario automatisé | Résultat attendu | Résultat obtenu |
| --- | --- | --- |
| Deux outils : lecture p. 2 puis calcul d'échéance | Encadré replié, ouverture/fermeture, ordre des appels et paramètres nommés | OK — test automatisé réussi |
| Réponse sans outil | Mention explicite, aucun encadré vide | OK — test automatisé réussi |
| Outil non connu de l'interface et résultat d'erreur | Identifiant affiché, aucun HTML exécuté | OK — test automatisé réussi |

Commande jouée : `cd frontend` puis `npm test` ; 23 tests réussis, dont les trois
scénarios ci-dessus dans `src/components/AgentAnswerCard.test.tsx`.

## Démonstration avec Groq

À jouer avec un contrat fictif : demander « Lis la clause de préavis et calcule
sa date de fin si je le donne aujourd'hui. » Déplier la trace, vérifier les outils
réellement choisis et prendre une capture contenant au moins deux appels et leurs
paramètres. Cette démonstration réelle reste à jouer ; les tests automatisés
utilisent des réponses simulées et ne sollicitent pas Groq.
