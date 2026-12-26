# WhatsApp : messages et appel vocal

## 0. Le plus simple : l'assistante dans l'application

`.\LANCER.bat` (ou `make tout`), puis onglet **Appel & Assistante (Telegram, WhatsApp)** : un avatar, un bouton **Appeler l'assistante** et un
bouton **M'appeler**. Le compte connecté est relié automatiquement. Il faut avoir lancé `.\run.ps1 voix` une fois.

**Sur le téléphone** (même Wi-Fi que le PC) : « Afficher le QR code », scanner, accepter l'avertissement du navigateur (le
certificat est créé sur le PC), toucher la page une fois, puis **Appeler** ; ou, depuis le PC, **Appeler mon téléphone** : la
page sonne. Windows demande d'autoriser Python sur le réseau : accepter. Un Wi-Fi public ou d'école peut isoler les
appareils : utiliser alors le partage de connexion du téléphone. Ce n'est pas un appel WhatsApp : c'est le même moteur
d'appel, dans le navigateur. Le QR code donne accès à votre compte pendant une heure : ne pas le partager.

Deux autres façons de l'utiliser :

| Mode | Compte Meta | Ce qui est réel |
|---|---|---|
| **Simulateur local** (conseillé pour la soutenance) | non | l'agent, les contrôles, la voix et l'appel WebRTC ; seul le réseau de Meta est remplacé |
| **Vrai WhatsApp** | oui | tout |

## 1. Simulateur : 3 commandes

```bash
make voix        # une seule fois : modèles de voix locaux, environ 560 Mo      (Windows : .\run.ps1 voix)
make api         # terminal 1                                                   (Windows : .\run.ps1 api)
make whatsapp    # terminal 2 -> http://localhost:8002/simulateur               (Windows : .\run.ps1 whatsapp)
make app         # terminal 3 -> http://localhost:8501                          (Windows : .\run.ps1 app)
```

1. Application web : se connecter (`tech.amine`), barre latérale → **Relier WhatsApp** → **Obtenir un code**.
2. Simulateur : envoyer ce code dans la conversation. Le numéro est relié.
3. Écrire une question, joindre une photo, dicter une note vocale ou cliquer sur **Appeler**.
4. Pendant l'appel : parler, ou cliquer sur une question de démonstration (elle est dite à votre place, utile dans une salle
   bruyante). Attendre la fin de la réponse avant de reparler.
5. Demander un ticket à l'oral, puis toucher **Approuver** dans la conversation : MaintiDoc confirme à voix haute.

Utiliser Chrome, Edge ou Safari sur la même machine (`localhost`) et autoriser le micro.

## 2. Vrai WhatsApp

### Le plus simple

1. Chez Meta, créer l'application et envoyer le message de test (étape 1 ci-dessous).
2. `winget install Cloudflare.cloudflared`, puis rouvrir le terminal.
3. `.\run.ps1 numero` : coller le jeton et le secret ; le reste est vérifié et rempli automatiquement.
4. `.\LANCER.bat` : le tunnel s'ouvre, le webhook est déclaré à Meta, le numéro s'affiche dans l'application.
5. Dans l'application, **Relier WhatsApp** → **Obtenir un code** ; envoyer ce code au numéro depuis WhatsApp, puis appeler.

Si le terminal affiche « A FAIRE une seule fois » (ou « à chaque lancement », quand Meta refuse l'adresse automatique), recopier l'adresse et le jeton de vérification affichés dans Meta, WhatsApp →
Configuration, puis s'abonner à `messages` et `calls`. Le jeton temporaire de Meta expire vite : refaire l'étape 3 quand c'est le cas. Les étapes manuelles suivent.

### Créer l'accès (chez Meta)

1. [developers.facebook.com](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started) : créer
   une application avec le cas d'usage WhatsApp. Meta fournit un **numéro de test** ; ajouter votre téléphone aux
   destinataires autorisés.
2. Relever le jeton d'accès, l'identifiant du numéro (*Phone number ID*) et le secret de l'application.
3. Remplir `.env` :

```ini
WHATSAPP_TOKEN=...
WHATSAPP_APP_SECRET=...
WHATSAPP_VERIFY_TOKEN=une-longue-chaine-de-votre-choix
WHATSAPP_PHONE_NUMBER_ID=...
WHATSAPP_NUMBER=...          # numéro public, chiffres seulement : active « Écrire » et « Appeler » dans l'application web
```

### Relier le webhook

`make whatsapp` écoute sur `localhost:8002`. Meta exige une adresse HTTPS publique : ouvrir un tunnel (par exemple
`cloudflared tunnel --url http://localhost:8002` ou `ngrok http 8002`), puis, dans l'application Meta, WhatsApp →
Configuration :

- URL de rappel : `https://<adresse-du-tunnel>/webhook` ; jeton de vérification : la valeur de `WHATSAPP_VERIFY_TOKEN` ;
- s'abonner aux champs **`messages`** et **`calls`**.

Par un tunnel, seul `/webhook` répond : l'assistante et le simulateur restent réservés au PC et au réseau local.

### Activer les appels

```bash
python -m frontends.whatsapp.server --activer-appels
```

Puis, depuis le téléphone : ouvrir la conversation et toucher l'icône d'appel, envoyer « appel » pour recevoir le bouton,
ou ouvrir `https://wa.me/call/<numéro>` (téléphone uniquement).

### MaintiDoc vous appelle

Écrire « appelle-moi » dans la conversation, ou toucher **M'appeler sur WhatsApp** dans l'application. Meta impose
l'autorisation de la personne : la première fois, WhatsApp affiche une demande ; l'appel part dès qu'elle est acceptée.
Contrôle de la configuration : `python -m frontends.whatsapp.server --verifier`.

### Conditions de Meta à connaître

- Les appels lancés **par l'entreprise** sont exclus pour les numéros d'entreprise des États-Unis, du Canada, d'Égypte, du
  Viêt Nam et du Nigeria. Un numéro de test américain peut donc recevoir vos appels sans pouvoir vous appeler.

- Un numéro de production doit avoir une limite de messagerie d'au moins **2 000 destinataires par jour**. D'après la
  documentation, cette limite n'est pas exigée pour les essais avec un numéro de test public. Les comptes *sandbox* sont
  réservés aux partenaires techniques.
- La FAQ de Meta demande une ligne de crédit attachée au compte pour l'API d'appel.
- Les appels lancés **par l'utilisateur** sont proposés partout où la Cloud API existe.

Sources : [appels](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling),
[appels de l'utilisateur](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/user-initiated-calls),
[réglages](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/call-settings/),
[FAQ](https://developers.facebook.com/documentation/business-messaging/whatsapp/calling/faq/).

## 3. Comment fonctionne un appel

```mermaid
sequenceDiagram
  participant T as Téléphone
  participant W as WhatsApp (ou simulateur)
  participant S as frontends/whatsapp
  participant A as API MaintiDoc
  T->>W: appel
  W->>S: webhook « connect » (offre SDP, signature HMAC)
  S->>W: pre_accept + réponse SDP
  T-->>S: audio WebRTC (Opus, chiffré DTLS-SRTP)
  S->>W: accept
  S-->>T: accueil parlé
  T-->>S: question parlée
  S->>S: fin de phrase (Silero), transcription (Parakeet), codes corrigés (« A L zéro un » → AL-01)
  S->>A: /ask avec le jeton de l'utilisateur
  A-->>S: réponse sourcée
  S-->>T: réponse courte à voix haute (Piper)
  S->>W: réponse complète, sources, schéma et boutons, par écrit
```

| Fichier | Rôle |
|---|---|
| `frontends/whatsapp/server.py` | webhook, simulateur |
| `frontends/whatsapp/cloud_api.py` | API de Meta, signature des webhooks |
| `frontends/whatsapp/assistant.py` | conversation, liaison du compte, validation des tickets |
| `frontends/whatsapp/calls.py` | appel WebRTC, entrant et sortant |
| `frontends/whatsapp/assistante.html` | assistante avec avatar |
| `frontends/whatsapp/connect.py` | configuration du vrai numéro, tunnel, webhook |
| `frontends/whatsapp/phone_access.py` | accès HTTPS depuis un téléphone du même Wi-Fi |
| `frontends/whatsapp/speech.py` | reconnaissance et synthèse vocales locales |
| `maintidoc/security/link_codes.py` | codes de liaison |

## 4. Sécurité

| Risque | Mesure | Test |
|---|---|---|
| Faux webhook | signature HMAC-SHA256 obligatoire, comparaison à temps constant | `test_signature_is_mandatory` |
| Mot de passe lisible dans la conversation | aucun mot de passe : code à usage unique, 5 minutes, seule l'empreinte est stockée | `test_link_code_is_single_use_and_hashed` |
| Numéro inconnu | aucun contenu, ni écrit ni oral | `test_unlinked_number_gets_nothing`, `test_unlinked_caller_hears_no_content` |
| Essais de codes au hasard | blocage après 5 échecs | `test_link_code_expiry_and_attempt_limit` |
| Ticket validé par erreur à l'oral | la voix ne valide jamais ; bouton dans la conversation, lié au numéro et au contenu exact | `test_full_voice_call`, `test_ticket_needs_the_owner_button` |
| Événement livré deux fois par Meta | chaque identifiant est traité une seule fois | `test_duplicate_events_are_processed_once` |
| Enregistrement des conversations | audio en mémoire seulement, transcription locale | — |

## 5. Limites

- Pendant que MaintiDoc parle, il n'écoute pas : on ne peut pas l'interrompre.
- Un nom propre ou un code rare peut être mal reconnu. MaintiDoc répète la question comprise avant de répondre.
- La session dure une heure, comme dans l'application web ; il faut ensuite relier à nouveau le numéro.
- Dans Docker, le service `whatsapp` reçoit les vrais webhooks. Le simulateur d'appel se lance hors Docker.
- WhatsApp fait transiter les messages par Meta : ne pas envoyer de données réelles dans le prototype.

## 6. Dépannage

| Symptôme | Solution |
|---|---|
| « Les appels ne sont pas activés » | `make voix`, puis relancer `make whatsapp` ; `http://localhost:8002/health` indique ce qui manque |
| « Code invalide ou expiré » | le code dure 5 minutes et sert une fois ; l'API et l'application web doivent partir du même dossier |
| Webhook refusé par Meta (403) | `WHATSAPP_VERIFY_TOKEN` différent de celui saisi chez Meta |
| Messages reçus par Meta mais ignorés | `WHATSAPP_APP_SECRET` incorrect : la signature est refusée |
| Le téléphone n'ouvre pas la page | même Wi-Fi, Python autorisé dans le pare-feu Windows, ou partage de connexion |
| Pas de son dans le simulateur | autoriser le micro ; sinon utiliser les questions de démonstration |
