# 🎧 SpotMatt

Moteur de recommandation musicale personnel basé sur **Spotify** et **Last.fm**.
SpotMatt explore tes artistes, ceux de tes artistes (1er/2ᵈ degré), te propose de nouveaux titres, et **apprend de tes 👍 / 👎** pour affiner les suggestions.

L'application existe sous deux formes qui partagent la même logique :

| Mode | Techno | Usage |
|------|--------|-------|
| 🖥️ **PC** | Python (FastAPI) | Crawler Spotify/Last.fm, construction du dataset, export de playlist |
| 📱 **PWA** | SvelteKit 5 + Tailwind (GitHub Pages) | Consulter les recommandations et noter les titres, **100 % hors-ligne** sur téléphone |

> Pourquoi deux modes ? L'API Spotify (OAuth, crawl) ne peut tourner que côté PC. Le téléphone, lui, reçoit un **bundle JSON** (dataset + avis) et fonctionne ensuite sans serveur.

---

## Sommaire
- [Fonctionnement](#fonctionnement)
- [Prérequis](#prérequis)
- [Installation](#installation)
- [Configuration des clés API](#configuration-des-clés-api)
- [Lancer l'application](#lancer-lapplication)
- [Déployer la PWA (GitHub Pages)](#déployer-la-pwa-github-pages)
- [Lancement automatique du serveur PC (Windows)](#lancement-automatique-du-serveur-pc-windows)
- [Utiliser l'app sur téléphone](#utiliser-lapp-sur-téléphone)
- [Développement et tests](#développement-et-tests)
- [Structure du projet](#structure-du-projet)
- [Dépannage](#dépannage)

---

## Fonctionnement

1. **Crawl** : à partir de ton profil Spotify, SpotMatt récupère tes artistes/titres, puis explore les artistes liés (1er et 2ᵈ degré), enrichis par Last.fm et Deezer (sans clé). Les artistes de départ changent à chaque crawl et le stock non noté est conservé.
2. **Dataset** : tout est stocké localement dans `data/` (jamais publié sur Git).
3. **Recommandations** : une carte par artiste, avec 2 ou 3 titres **solo** pour l'évaluer, et environ 20 % d'exploration. Un mélange hybride (`hybrid_mixer`) fusionne les sources, filtre ce que tu connais déjà et ré-ordonne en temps réel via les arêtes du graphe (`edges`) et les préférences de langue.
4. **Feedback** : chaque 👍/👎 ajuste les scores des artistes/genres similaires (matching exact Unicode), ainsi que le poids des artistes sources et des styles, et masque les titres rejetés. « Plus tard » met un artiste de côté pendant 14 jours.
5. **Synchro PC ↔ téléphone** : deux modes complémentaires :
   - **Automatique (Cloud)** : via un **Gist secret GitHub** (fusion horodatée sans perte, gestion des suppressions).
   - **Manuelle / Hors-ligne** : via `dataset.enc` (chiffré sur GitHub Pages) et l'export/import `spotmatt_bundle.json` dans IndexedDB.

```
PC (Python)  ──dataset.enc / bundle──▶  PWA téléphone (hors-ligne)
   ▲                                           │ 👍/👎 stockés en IndexedDB
   └────── GitHub Gist secret (ou bundle) ◀────┘
```

## Prérequis

- **Python ≥ 3.12** et [**uv**](https://docs.astral.sh/uv/) (gestionnaire de paquets)
- **Node.js ≥ 20** et npm (uniquement pour la PWA)
- **Git**
- Un compte **Spotify** et une application développeur Spotify
- (Optionnel) une clé API **Last.fm** : si l'accès est refusé (« Pro Required »), Deezer fournit les artistes proches, les styles et la popularité, sans clé

## Installation

```bash
git clone https://github.com/Neplexx/SpotMatt.git
cd SpotMatt

# Backend Python
uv sync

# Frontend PWA
cd web
npm install
npm run build      # génère web/build, servi ensuite par server.py
cd ..
```

## Configuration des clés API

1. Va sur le [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) → **Create app**.
2. Ajoute comme *Redirect URI* : `http://127.0.0.1:8888/callback`.
3. Copie le Client ID et le Client Secret.
4. (Optionnel) Crée une clé sur [Last.fm API](https://www.last.fm/api/account/create).
5. Copie le fichier d'exemple puis remplis-le :

```bash
cp .env.example .env     # Windows : copy .env.example .env
```

```env
SPOTIPY_CLIENT_ID="..."
SPOTIPY_CLIENT_SECRET="..."
SPOTIPY_REDIRECT_URI="http://127.0.0.1:8888/callback"
LASTFM_API_KEY="..."        # optionnel
GITHUB_TOKEN="ghp_..."      # optionnel (synchro Gist côté serveur + auto-config UI)
SPOTMATT_GIST_ID="..."      # optionnel (ID du Gist secret existant)
```

> ⚠️ `.env`, `data/` et `.cache*` sont ignorés par Git : tes secrets et données restent chez toi.

Au premier crawl, un navigateur s'ouvre pour autoriser l'accès à ton compte Spotify.

## Lancer l'application

### Version PC complète (recommandé)

```bash
uv run python server.py
```
Ouvre ensuite <http://127.0.0.1:8000>. Depuis l'interface :
1. **🔄 Actualiser le Graphe** : lance le crawl et construit le dataset.
2. Parcours les recommandations, note-les avec 👍 / 👎.
3. **📲 Sync / JSON** : exporte le bundle pour le téléphone.

### Interface unique : PWA SvelteKit

L'interface historique NiceGUI (`app.py`) a été retirée : seule la PWA (`web/`) est maintenue.

### Mode développement frontend

```bash
uv run python server.py        # terminal 1 (API sur :8000)
cd web && npm run dev          # terminal 2 → http://localhost:5173 (proxy /api → :8000)
```

## Déployer la PWA (GitHub Pages)

Une seule commande, sans `git push` de la branche principale :

```bash
cd web
npm run deploy
```

Elle construit le site avec le bon chemin (`/SpotMatt`), exporte ton dataset local, le **chiffre** (AES-GCM, mot de passe demandé ou variable `SPOTMATT_PASSPHRASE`) dans `dataset.enc`, puis publie le tout sur la branche `gh-pages`. Ajoute `-- --no-data` pour déployer sans dataset.

> 🔐 Le fichier publié est public mais illisible sans ton mot de passe. Choisis-en un solide.

**Une seule fois** côté GitHub : *Settings → Pages → Source : Deploy from a branch → `gh-pages` / `/ (root)`* (dépôt public).
L'app est alors disponible sur `https://<utilisateur>.github.io/SpotMatt/`.

## Lancement automatique du serveur PC (Windows)

Pour que la PWA ouverte depuis ton PC démarre le serveur Python **à la demande**, sans rien laisser tourner en permanence :

```powershell
.\scripts\install_launcher.ps1
```

Cela enregistre (une fois) le protocole `spotmatt://` pour ton utilisateur. Ensuite :
- ouvrir la page sur le PC → elle lance `spotmatt://start` → le serveur démarre caché ;
- le serveur **s'arrête seul après ~3 min sans requête** (onglet fermé) ;
- le navigateur peut demander d'autoriser l'ouverture du lien et l'accès au réseau local : accepte (« toujours autoriser »).

Pour désinstaller : supprime la clé de registre `HKCU\Software\Classes\spotmatt`.

## Utiliser l'app sur téléphone

1. Ouvre l'URL GitHub Pages dans Safari (iPhone) ou Chrome (Android).
2. Installe-la : **Partager → Sur l'écran d'accueil** (iPhone) / **Installer l'application** (Android).
3. Au premier lancement, saisis le mot de passe du dataset (mémorisé ensuite) : l'app télécharge et déchiffre `dataset.enc` automatiquement, puis fonctionne hors-ligne.
4. Pour mettre à jour le dataset : relance `npm run deploy` sur le PC, puis rouvre l'app.

### Synchronisation automatique des avis (GitHub Gist Secret)

Pour synchroniser automatiquement vos likes et dislikes (👍 / 👎) entre le téléphone et l'ordinateur **sans laisser le PC allumé**, SpotMatt utilise un **Gist secret** sur votre compte GitHub comme passerelle cloud gratuite et privée.

#### 1. Générer le Token GitHub (une seule fois)
1. Rendez-vous sur [GitHub → Settings → Developer Settings → Personal access tokens → Tokens (classic)](https://github.com/settings/tokens).
2. Cliquez sur **Generate new token (classic)**.
3. Donnez-lui un nom (ex. : `SpotMatt Sync`) et cochez uniquement le scope **`gist`** (lecture et écriture de Gists).
4. Cliquez sur **Generate token** et copiez le token généré (`ghp_...`).

#### 2. Lier le premier appareil (ex. votre PC)
1. Dans SpotMatt, ouvrez la modale **📲 Sync / JSON**.
2. Dans la section **Synchro Cloud (Gist)** :
   * Collez votre token GitHub (`ghp_...` ou `github_pat_...`).
   * Laissez le champ **Gist ID** vide (ou collez un ID / URL de Gist existant).
3. Cliquez sur **Connecter / Créer le Gist**.
4. SpotMatt détecte automatiquement un Gist `spotmatt_feedback.json` déjà présent sur votre compte (ou en crée un nouveau s'il n'existe pas) et affiche l'ID avec un bouton **📋 Copier**.
5. Cliquez sur **Copier** pour placer l'ID complet dans votre presse-papiers.

#### 3. Connecter votre téléphone
1. Sur votre téléphone, ouvrez la PWA SpotMatt puis la modale **📲 Sync / JSON**.
2. Collez votre **Token GitHub** (le **Gist ID** est optionnel : s'il est laissé vide, SpotMatt retrouvera automatiquement `spotmatt_feedback.json`).
3. Cliquez sur **Connecter / Créer le Gist**.

> 💡 La configuration Gist est persistée à la fois dans `localStorage` et `IndexedDB` pour résister aux purges de cache mobile (iOS). Elle est aussi incluse dans les exports `spotmatt_bundle.json`.

#### 4. Fonctionnement au quotidien
* **À chaque vote (👍 / 👎) ou export de playlist** : L'avis est enregistré immédiatement en local (`IndexedDB`), puis envoyé automatiquement au Gist secret en tâche de fond (requête groupée avec anti-rebond).
* **Au lancement de l'application** : SpotMatt interroge le Gist secret et fusionne automatiquement les avis de tous vos appareils via leur horodatage (`updated_at`) et les suppressions (`removed`), évitant les conflits et la réapparition d'avis supprimés.
* **Configuration PC via `.env`** : Renseigner `GITHUB_TOKEN` (ou `GH_TOKEN`) et `SPOTMATT_GIST_ID` dans `.env` permet au serveur Python de synchroniser `data/feedback.json` au démarrage et de pré-configurer automatiquement l'interface PC via `/api/bundle`.
* **Alternative manuelle** : L'import / export du fichier `spotmatt_bundle.json` (avec fusion automatique des avis) reste toujours accessible sans compte GitHub.

> Limites sur le téléphone : crawler, export de playlist Spotify et OAuth nécessitent le serveur PC. Les navigateurs mobiles bloquent aussi les appels `https → http://127.0.0.1`, d'où le passage par le bundle JSON.

## Développement et tests

```bash
uv run pytest -q --tb=short     # tests Python
uv run ruff check .             # lint
cd web && npm run check         # svelte-check / TypeScript
```

## Structure du projet

```
SpotMatt/
├── server.py              # API FastAPI + service de web/build
├── src/spotmatt/          # Logique métier (Spotify, Last.fm, Deezer, mixer, feedback…)
├── tests/                 # Tests pytest
├── scripts/               # Lanceur Windows (spotmatt://)
├── web/                   # PWA SvelteKit
│   ├── src/routes/        # Page principale
│   ├── src/lib/           # recommender.ts, storage.ts (IndexedDB), gistSync.ts
│   ├── static/            # sw.js, manifest, icônes
│   └── scripts/deploy.mjs # npm run deploy
└── data/                  # Dataset local (ignoré par Git)
```

## Dépannage

| Symptôme | Solution |
|----------|----------|
| « Mode Hors-Ligne » sur PC | Le serveur n'est pas lancé : `uv run python server.py` ou bouton **🖥️ Lancer le serveur PC** |
| « Synchro Cloud (Gist) » reste sur *Non configuré* sur PC | Vérifie `GITHUB_TOKEN` et `SPOTMATT_GIST_ID` dans `.env` puis redémarre `server.py`, ou saisis le token dans la modale **📲 Sync / JSON** |
| Ancienne version affichée / erreur de service worker | DevTools → Application → *Unregister* le SW, vider les données du site, `Ctrl+Shift+R` |
| `spotmatt://` ne fait rien | Vérifie la clé `HKCU\Software\Classes\spotmatt` et que `uv` est dans le `PATH` |
| Brave / Firefox bloquent `127.0.0.1` | Désactive les Shields pour le site / autorise l'accès au réseau local |
| Erreur OAuth Spotify | La Redirect URI du dashboard doit être identique à `SPOTIPY_REDIRECT_URI` |
| Page blanche sur GitHub Pages | Vérifie que `web/static/.nojekyll` est bien dans la branche `gh-pages` |

## Auteur

Mattéo DETALLE — projet personnel.
