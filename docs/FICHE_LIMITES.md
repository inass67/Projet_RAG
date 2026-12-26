# Fiche de limites et conditions d'utilisation (livrable 5)

**MaintiDoc est une aide documentaire.** Il ne pilote aucun équipement, ne garantit aucun diagnostic et ne remplace
ni les procédures de sécurité ni un technicien habilité.

## Usages autorisés
- Rechercher dans les manuels et procédures **autorisés** une information sourcée (page + élément).
- Décrire une photographie (voyants, codes lisibles) et la confronter aux documents.
- Consulter l'historique des interventions et les tickets ouverts (via MCP, selon vos droits).
- Préparer un **brouillon** de ticket, puis le créer **après votre approbation explicite** du contenu exact.

## Usages interdits / hors périmètre
- Failover, modification du zoning, suppression de LUN, redémarrage, reconstruction, remplacement à chaud.
- Diagnostic à partir d'une seule photo : une ressemblance visuelle ne confirme rien (manuel §4).
- Toute décision de sécurité des personnes ou des données sans technicien habilité.

## Équipements couverts
| Équipement | Document | Groupe |
|---|---|---|
| Baie SAN-LAB 2000 (fictive) | SAN-MAN-001 rév. 1.1 | maintenance |

Le switch SW-FC 200 (SWF-MAN-002) n'existe que dans le **corpus de test** (`tests/corpus_test`) : il sert à vérifier la distinction entre familles d'équipements, il n'est pas proposé dans l'application.
Tous les identifiants, alarmes, composants et incidents sont **fictifs** ; ils ne correspondent à aucun modèle constructeur.

## Quand MaintiDoc s'abstient ou demande une précision
- photo illisible, équipement non identifiable, code d'alarme absent de la photo ;
- code cité inconnu des documents, question hors du périmètre documentaire ;
- sources contradictoires (ex. un voyant orange n'a pas le même sens sur la baie et sur le switch) ;
- demande qui dépasse son rôle documentaire (action sur l'équipement).

## Risques résiduels
- Le modèle peut mal lire une photo ; vérifiez toujours le code affiché et la source citée.
- La détection d'injection repose sur des motifs ; une attaque inédite peut ne pas être reconnue (les actions restent
  néanmoins bloquées sans approbation humaine).
- À l'oral (appel, note vocale), un code peut être mal reconnu : MaintiDoc répète la question comprise ; vérifiez-la.
- Les messages WhatsApp transitent par Meta ; la transcription vocale, elle, reste locale.
- Les mesures publiées ont été obtenues en mode hors-ligne, sur un petit corpus ; elles doivent être refaites avec les
  modèles et sur le matériel cible.

## Conditions d'utilisation
Compte nominatif (jeton d'une heure) ; données réelles interdites dans le prototype ; toute création de ticket engage
l'utilisateur qui l'approuve ; journaux techniques conservés 30 jours, sans contenu des questions par défaut.
