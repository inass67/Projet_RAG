# MaintiDoc dans Telegram

Texte, photo ou message vocal : le bot répond avec ses sources, et à voix haute si la question était vocale. Un ticket n'est
créé qu'après **Approuver**. Un bot Telegram ne peut pas recevoir d'appel ; l'appel vocal avec avatar reste dans
l'application web.

Les réponses tiennent en **un court paragraphe**, suivi de la source. `/details` envoie la réponse complète, toutes les sources et
le schéma. Sans modèle de langage, le paragraphe est assemblé uniquement avec les mots du manuel
(`maintidoc/generation/short_answer.py`) ; avec un modèle, sa réponse est raccourcie.

## Première fois

1. Double-cliquer sur `TELEGRAM.bat` (Mac : `make telegram`).
2. Dans Telegram, ouvrir [@BotFather](https://t.me/BotFather), envoyer `/newbot`, un nom, puis un identifiant qui finit par `bot`.
3. **Copier** le jeton sur le PC ([Telegram Web](https://web.telegram.org)). Il est détecté dans le presse-papiers, vérifié puis
   enregistré dans `.env`, sans être affiché. MaintiDoc démarre ensuite.
4. Dans l'application : se connecter, **Relier Telegram**, scanner le QR code, toucher **Démarrer**.

Ensuite, `LANCER.bat` suffit : le bot démarre avec l'application. Après un redémarrage ou une heure, relier de nouveau (étape 4).

## Fonctionnement

| Point | Choix |
|---|---|
| Réseau | le PC interroge Telegram (`getUpdates`) : ni tunnel, ni adresse publique |
| Droits | la conversation agit avec le compte relié, par l'API : RBAC, quotas, audit |
| Connexion | code à usage unique (5 minutes), ou `/login identifiant mot-de-passe` (message supprimé) |
| Voix | reconnue et synthétisée sur le PC ; rien n'est enregistré sur le disque |
| Groupes | ignorés : seules les conversations privées sont acceptées |

## En cas de problème

- « ce bot est déjà lancé ailleurs » : fermer l'autre MaintiDoc.
- Jeton refusé, ou à remplacer : `.\.venv\Scripts\python.exe -m frontends.telegram_bot --configurer --nouveau`.
- Jeton montré par erreur : dans BotFather, `/revoke`, puis la commande ci-dessus.
