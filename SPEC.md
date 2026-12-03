# GigGrep — Spécification technique

Application personnelle de veille concerts en Île-de-France hébergée sur un dépôt GitHub public (`s-tilly/giggrep`) et déployée via un conteneur Podman unique (image construite par GitHub Actions sur `ghcr.io/s-tilly/giggrep`).

Fonctionnalités principales :

1. Surveille des salles et agrégateurs configurables (HTML via LLM, RSS, Ticketmaster API).
2. Alerte par e-mail dès qu'un artiste suivi est programmé.
3. Propose une vue inversée « Par salle » pour explorer la programmation musicale locale avec liens directs vers les fiches spectacles.

## 1. Stack, architecture et contraintes strictes

* **Langage & Framework :** Python 3.13, **Django 5.2 LTS**, package projet `config/` (`config/settings.py`, `config/urls.py`, `config/wsgi.py`) et une seule application Django nommée `giggrep/`, avec `manage.py` à la racine.
* **Fuseau horaire :** `TIME_ZONE = "Europe/Paris"`, `USE_TZ = True`.
* **Base de données :** SQLite uniquement (configurable via `DB_PATH`, défaut `BASE_DIR / "data" / "db.sqlite3"` avec création automatique du répertoire parent, `/app/data/db.sqlite3` en conteneur) configurée dans `settings.py` avec :
  * `OPTIONS = {"transaction_mode": "IMMEDIATE", "timeout": 20, "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;"}`
* **Configuration locale / conteneur (`settings.py`) :**
  * Chargement optionnel d'un éventuel `.env` à la racine s'il existe, sans jamais écraser les variables d'environnement déjà définies (ex. injectées par Podman).
  * Si `DEBUG=True` et `EMAIL_HOST` est vide, bascule automatique sur `django.core.mail.backends.console.EmailBackend` (e-mails affichés dans `stdout`, aucun serveur SMTP requis pour tester).
* **Serveur web :** `gunicorn` + `whitenoise` (un seul conteneur, pas de Nginx interne).
* **LLM :** SDK officiel **`google-genai`** (ne pas utiliser l'ancien `google-generativeai`).
  * Modèle configurable via `GEMINI_MODEL` (défaut : `gemini-4-hydrogen`).
  * Raisonnement configurable via `GEMINI_THINKING_LEVEL` (défaut : `LOW`) via `ThinkingConfig(thinking_level=...)` (ne pas utiliser `thinking_budget`).
  * Sorties structurées strictes via schémas **Pydantic**, sans aucun tool calling.
  * **Lecture paresseuse des clés API :** `GEMINI_API_KEY` et `TICKETMASTER_API_KEY` ne doivent être lues qu'au moment d'exécuter un appel API, jamais à l'import de `settings.py` (indispensable pour la CI et `collectstatic` au build).
* **Collecte HTTP/HTML/RSS :** `httpx`, `beautifulsoup4`, `markdownify`, `feedparser`.
* **Dépendances & Qualité :** versions bornées par version majeure dans `requirements.txt` (ou `pyproject.toml` + lockfile), et configuration `ruff` dans `pyproject.toml` activant les règles `E`, `F`, `I`, `UP`, `B` et **`S` (Bandit / sécurité Python)** (avec exception `S101` limitée aux fichiers de tests).
* **Organisation du code :** isoler la logique métier hors des vues et des commandes dans `giggrep/services/` avec typage Python explicite :
  * `http.py` (client `httpx` partagé, garde-fous `Content-Type` / taille 5 Mo, retries, nettoyage HTML et conversion Markdown)
  * `collectors/` (architecture extensible en registre de collecteurs légers, sans système dynamique complexe) :
    * `base.py` (`BaseCollector` avec `collect(source, active_artists, *, force=False) -> CollectionResult`, attribut de classe `watchdog_drop_check: bool = True`, modèles `CandidateEvent` / `CollectionResult` / `TokenUsage`, et registre `COLLECTORS` + fonction `get_collector(source_type)`)
    * `html_llm.py`, `rss.py`, `ticketmaster.py`, `opendata_paris.py`, `sunset_sunside.py`, `paris_jazz_club.py`, `baiser_sale.py`, `olympia.py`, `zenith_paris.py` (les collecteurs enregistrés par défaut ; tout futur connecteur spécifique à une salle ou plateforme — API JSON, pagination, OpenAgenda… — s'ajoute comme un fichier autonome dans ce dossier)
  * `llm.py` (wrapper `google-genai`, schémas Pydantic, retries, comptage des tokens)
  * `matcher.py` (normalisation, déduplication, re-matching local)
  * `notifier.py` (construction et envoi des e-mails)
  * `calendar.py` (export iCalendar `.ics` RFC 5545 en Python pur, zéro dépendance)
* **UI :** Templates Django HTML classiques + **PicoCSS** (un seul fichier CSS vendored en local dans `static/`, aucune dépendance CDN obligatoire) + jeu de favicons locaux (`static/giggrep/favicon.svg`, `favicon-32x32.png`, `favicon.ico`, `apple-touch-icon.png`).
* **Logging & masquage des secrets :** structuré (timestamp, niveau, module) uniquement sur `stdout`/`stderr` ; aucun fichier `.log` écrit dans le conteneur. Une fonction de redaction masque systématiquement les paramètres d'URL sensibles (en particulier `apikey=...` utilisé par Ticketmaster) et n'expose jamais d'en-têtes secrets (`Authorization`, `x-goog-api-key`) ni dans les logs `stdout`, ni dans `ScrapeLog.message`, ni dans les e-mails Watchdog.
* **Documentation (`README.md` & `README-fr.md`) :** fournir à la racine un `README.md` en **anglais** pointant dès le haut vers sa version française `README-fr.md` (et lien retour vers `README.md` dans `README-fr.md`). Mentionner explicitement **très haut** dans les deux fichiers que le projet est *vibecodé* avec **Antigravity + Gemini**. Le reste présente classiquement le projet : fonctionnalités, architecture/stack, **tests et exécution en local exclusivement via conteneur Podman** (`podman build`, `podman run`, `podman exec`, sans recommander d'exécution Python directe sur la machine hôte), configuration `.env` (`chmod 600 /opt/giggrep/.env`), déploiement serveur Podman/Quadlet + Apache, création initiale du superuser (`podman exec -it giggrep python manage.py createsuperuser`) et commandes CLI (`load_seed`, `sync_concerts`).
* **Consignes agents (`AGENTS.md`) :** créer un fichier concis `AGENTS.md` (20–30 lignes max) à la racine du dépôt résumant les garde-fous permanents afin qu'ils soient chargés automatiquement lors des futures sessions :
  * Stack, interdictions strictes, commandes de vérification (`ruff check .` et `SECRET_KEY=test-only python manage.py test`), règle `load_seed`, et pointeur vers `SPEC.md`.
  * **Ajout d'une nouvelle salle :** toujours privilégier d'abord une simple entrée dans `seed.json` avec `html_llm` ou `rss` (zéro code) ; si la salle expose une API JSON dédiée, de la pagination ou un format spécial, créer un fichier autonome dans `giggrep/services/collectors/<nom>.py`, l'enregistrer dans `COLLECTORS`, ajouter son test hors-ligne et son entrée dans `seed.json`.
  * **Tests systématiques :** obligation explicite d'ajouter ou mettre à jour des **tests unitaires** (services, collecteurs, helpers) et des **tests Django** (`TestCase`, `Client` pour les vues/formulaires/auth, `call_command` pour la CLI, `mail.outbox` pour les e-mails) 100 % hors-ligne pour toute nouvelle fonctionnalité, évolution ou correction de bug, et de vérifier que toute la suite passe avant de conclure.
  * **Synchronisation de la doc :** obligation explicite de mettre à jour `SPEC.md` (ainsi que `README.md` / `README-fr.md` si la configuration, les commandes ou le déploiement changent) à chaque modification du code affectant le comportement, les modèles, la configuration, les commandes ou le déploiement, sans attendre qu'on le rappelle.

### Interdictions explicites

* Pas de PostgreSQL, pas de Redis, pas de Celery / tâches asynchrones.
* Pas de Django REST Framework (DRF).
* Pas de React/Vue/Tailwind ni aucune chaîne de build Node/npm.
* Pas de Playwright / navigateur headless.
* Pas de démon cron dans le conteneur (déclenchement par l'hôte via `podman exec`).
* Pas de filtre Django `|safe` sur des données issues du scraping ou du LLM.
* **Zéro secret** dans le dépôt Git, dans les tests, ni dans les `ARG`/`ENV` du `Containerfile`.

## 2. Modèles de données (`giggrep/models.py`)

1. **`Artist`**
   * `raw_input` (CharField) : saisie initiale.
   * `canonical_name` (CharField, unique) : nom normalisé.
   * `aliases` (JSONField, default=list) : variantes orthographiques, projets parallèles, membres clés.
   * `disambiguation` (CharField, blank=True) : courte note de genre/contexte (ex. `"jazz funk flûte"`).
   * `active` (BooleanField, default=True).
   * `created_at` (DateTimeField, auto_now_add=True).

2. **`Source`**
   * `name` (CharField, unique)
   * `url` (URLField)
   * `website_url` (URLField, blank=True) : URL officielle de la programmation lorsque `url` pointe vers une API (ex. Philharmonie via OpenData Paris) ; propriété `public_program_url` avec fallback sur `url`.
   * `zone` (CharField, choices: `ouest`, `paris_jazz`, `paris_salles`, `agregateur`, default=`paris_salles`, blank=True) : regroupement géographique/thématique pour les filtres et l'annuaire.
   * `address` (CharField, max_length=255, blank=True) : adresse postale complète du lieu (affichée dans `/lieux/` et incluse dans l'export `.ics`).
   * `source_type` (CharField, max_length=50) : clé du registre `COLLECTORS` (par défaut : `html_llm`, `rss`, `ticketmaster`, `opendata_paris`, `sunset_sunside`, `paris_jazz_club`, `baiser_sale`, `olympia`, `zenith_paris`, extensible sans migration Django). Validé dans `Source.clean()` contre les collecteurs enregistrés, avec liste déroulante dynamique dans le formulaire Django Admin.
   * `browseable` (BooleanField, default=True) : si `True`, apparaît dans la vue « Par salle ».
   * `active` (BooleanField, default=True)
   * `parser_hint` (TextField, blank=True) : consigne optionnelle transmise au collecteur ou au LLM (ex. résoudre le lien de saison en cours depuis la page d'accueil).
   * `last_content_hash` (CharField, max_length=64, blank=True)
   * `last_event_count` (IntegerField, default=0)
   * `last_changed_at` (DateTimeField, null=True, blank=True)
   * `consecutive_errors` (IntegerField, default=0)
   * `last_watchdog_alert_at` (DateTimeField, null=True, blank=True) : horodatage du dernier e-mail d'alerte watchdog envoyé pour cette source (cooldown anti-spam).

3. **`Event`**
   * `source` (ForeignKey `Source`, CASCADE)
   * `title` (CharField) : intitulé du spectacle.
   * `artist_text` (CharField) : nom(s) d'artiste(s) tel qu'affiché.
   * `venue` (CharField) : nom de la salle.
   * `date` (DateField)
   * `time_str` (CharField, max_length=20, blank=True)
   * `event_url` (URLField) : lien validé (`http`/`https` uniquement) vers la fiche du spectacle (ou fallback sur `source.url`).
   * `category` (CharField, choices: `jazz_groove`, `autre_musique`, `hors_musique`, default=`autre_musique`)
   * `matched_artists` (ManyToManyField `Artist`, blank=True)
   * `starred` (BooleanField, default=False) : permet d'épingler un concert ponctuel dans `/` (« ★ Intéressé ») sans suivre durablement l'artiste.
   * `unique_hash` (CharField, max_length=64, unique=True) : hash déterministe de `(date, venue_normalisé, titre_normalisé)` pour éviter les doublons.
   * `first_seen_at` (DateTimeField, auto_now_add=True)
   * `notified_at` (DateTimeField, null=True, blank=True)
   * `digest_sent_at` (DateTimeField, null=True, blank=True) : horodatage du dernier envoi dans `--local-digest`.

4. **`ScrapeLog`**
   * `source` (ForeignKey `Source`, CASCADE)
   * `ran_at` (DateTimeField, auto_now_add=True)
   * `status` (CharField, choices: `ok`, `unchanged`, `warning`, `error`)
   * `events_found` (IntegerField, default=0)
   * `new_events` (IntegerField, default=0)
   * `prompt_tokens` (IntegerField, default=0)
   * `output_tokens` (IntegerField, default=0)
   * `thoughts_tokens` (IntegerField, default=0)
   * `message` (TextField, blank=True)

## 3. Pipeline de collecte (`python manage.py sync_concerts`)

Options CLI :

* `--force` : ignore le cache `last_content_hash` et force l'extraction LLM.
* `--source <id ou nom>` : synchronise une seule source.
* `--dry-run` : exécute sans envoyer d'e-mails.
* `--local-digest` : envoie en plus un récapitulatif des concerts musique à venir (`jazz_groove`, `autre_musique`) sur les sources `browseable=True` ayant `digest_sent_at=None`, puis renseigne `digest_sent_at` (fonctionne aussi bien en exécution quotidienne qu'hebdomadaire).

Exécution globale :

* **Verrou exclusif :** acquiert un verrou non bloquant `fcntl.flock` sur `/app/data/sync.lock` (chemin dérivé du répertoire de `DB_PATH`). Si une exécution est déjà en cours, quitte proprement avec un log d'avertissement.
* **Isolation :** chaque `Source` active s'exécute dans son propre `try/except`.
* **Garde-fous HTTP & Gemini :**
  * `httpx` avec `User-Agent` standard, timeout 30s, `max_redirects=5`, vérification du `Content-Type` (`text/html`, `xml`, `rss`, `atom`, `json` selon le type), plafond de taille de réponse à **5 Mo** avant parsing, et **garde-fou SSRF** rejetant les hôtes privés/loopback/link-local (`localhost`, `127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `::1`, `fc00::/7`) avant chaque requête (URL initiale, découverte RSS, `follow_url` et redirections).
  * Retry exponentiel (3 essais max) sur les erreurs HTTP/Gemini `429` et `5xx`.
  * Pause configurable entre deux appels Gemini (`GEMINI_DELAY_SECONDS`, défaut `1.0`).
  * Cumul des métriques `response.usage_metadata` dans `ScrapeLog` : mapper `prompt_token_count`, `candidates_token_count` et `thoughts_token_count` (avec `or 0` si `None`) vers `prompt_tokens`, `output_tokens` et `thoughts_tokens`.

1. **Collecte via le registre de collecteurs (`giggrep/services/collectors/`) :**
   Chaque collecteur implémente `BaseCollector.collect(source, active_artists, *, force=False) -> CollectionResult` (statut `ok`/`unchanged`/`skipped`, liste de `CandidateEvent`, `total_items_found`, `content_hash`, `valid_urls` optionnel, `warnings`, `TokenUsage`). Le pipeline commun (`sync_concerts`) gère uniformément la validation post-collecte, l'upsert, le Watchdog, le logging des tokens et les e-mails :
   * **`rss`** (`rss.py`, `watchdog_drop_check=True`) : lecture via `feedparser` (avec détection automatique de `<link rel="alternate" type="application/rss+xml">` si l'URL pointe vers la page agenda). Calcule le hash des entrées ; si changé, passe les nouvelles entrées (titre, description/résumé, lien) au LLM en sortie structurée pour extraire `date_iso`, `time_str`, `artist_text`, `venue` (défaut `source.name`), `category` et `matched_artist_ids` (ne pas se fier à `<pubDate>` qui reflète la publication de l'article et non la date du spectacle). `total_items_found` correspond au nombre total d'entrées présentes dans le flux (et non uniquement aux nouvelles entrées du run).
   * **`ticketmaster`** (`ticketmaster.py`, `watchdog_drop_check=False`) : si `TICKETMASTER_API_KEY` est définie, interroge Ticketmaster Discovery API (rayon 30 km autour de Paris) pour les `Artist` actifs, puis filtre les résultats (via `matcher.py` ou validation LLM groupée) pour écarter homonymes et groupes hommage/tributes avant upsert. Si la clé est vide, renvoie `status="skipped"` sans erreur.
   * **`opendata_paris`** (`opendata_paris.py`, `watchdog_drop_check=True`) : interroge l'API publique OpenData Paris (`que-faire-a-paris-`, v2.1 JSON, sans clé API ni appel LLM) en filtrant sur `address_name like "<parser_hint ou source.name>"` et `date_start >= aujourd'hui`, calcule le hash SHA-256 pour court-circuiter si inchangé, classe la catégorie d'après les tags/descriptif et rattache les artistes suivis via `matcher.py` (utilisé notamment pour la Philharmonie de Paris dont l'agenda web est rendu en JS).
   * **`sunset_sunside`** (`sunset_sunside.py`, `watchdog_drop_check=True`) : collecteur HTML mensuel dédié au Sunset-Sunside (zéro token LLM), détecte les pages mensuelles à venir `/agenda/YYYY/MM/` jusqu'à `MAX_PAGES_PER_SOURCE`, parse directement les fiches concerts (date principale hors `.crosssell`, salle Sunset/Sunside, horaires, titre, URL), classe en `jazz_groove` et rattache les artistes via `matcher.py` avec court-circuit SHA-256.
   * **`paris_jazz_club`** (`paris_jazz_club.py`, `watchdog_drop_check=False`) : collecteur de recherche par artiste sur l'agrégateur Paris Jazz Club (`GET /fr/agenda?q=<canonical_name>`, zéro token LLM), parse les cartes Schema.org `http://schema.org/Event` (`startDate`, `name`, `location`, `href`), exclut dates passées et tributes via `matcher.artist_matches_text` et classe en `jazz_groove`.
   * **`baiser_sale`** (`baiser_sale.py`, `watchdog_drop_check=True`) : collecteur HTML paginé dédié au Baiser Salé (`/fr/agenda` et `/fr/agenda/page-2..N` borné par `MAX_PAGES_PER_SOURCE`, zéro token LLM), parse `.agenda-list` (`.date-timeline` + `.artist-wrapper`), classe en `jazz_groove`, rattache via `matcher.py` et court-circuite par SHA-256.
   * **`olympia`** (`olympia.py`, `watchdog_drop_check=True`) : collecteur API REST JSON WordPress dédié à L'Olympia (`/wp-json/df-elastic-search/v1/search-evenements/`, zéro token LLM), parcourt à rebours depuis la dernière page `nb_pages` (borné par `MAX_PAGES_PER_SOURCE`) pour extraire l'ensemble des dates futures, déduit la catégorie depuis `terms`, rattache via `matcher.py` et court-circuite par SHA-256.
   * **`zenith_paris`** (`zenith_paris.py`, `watchdog_drop_check=True`) : collecteur JSON dédié au Zénith Paris – La Villette (`/json/open-agenda/shows`, zéro token LLM), filtre les dates futures et écarte brouillons/annulations (`Aucun événement publié`, `annulé`), construit les liens `/shows/<slug>`, rattache via `matcher.py` et court-circuite par SHA-256.
   * **`html_llm`** (`html_llm.py`, `watchdog_drop_check=True`) :
     * Détecte avant nettoyage de `<nav>` un éventuel lien de pagination vers la page suivante (`<link rel="next">`, `<a rel="next">`, ou lien « Page suivante » / « Next page » sur le même domaine) et suit automatiquement la pagination avec anti-boucle jusqu'au plafond configurable `MAX_PAGES_PER_SOURCE` (défaut : **5 pages**, ex. Salle Pleyel, Le Trianon).
     * Extrait la balise `<main>` au contenu textuel le plus riche (en cas de multiples `<main>`, ou `<body>` en fallback) après suppression des balises `<script>`, `<style>`, `<nav>`, `<footer>`, `<header>`, `<svg>`.
     * Convertit tous les attributs `href` relatifs en URLs absolues via `urllib.parse.urljoin(source.url, href)` et collecte l'ensemble `valid_urls` (uniquement schémas `http`/`https`) sur l'ensemble des pages collectées.
     * Convertit les blocs nettoyés en Markdown minimal (en conservant les liens `[texte](url)`).
     * Calcule le SHA-256 du Markdown combiné. Si identique à `source.last_content_hash` (et pas `--force`), renvoie `status="unchanged"` (**zéro appel LLM**).
     * Si le Markdown dépasse ~30 000 caractères, le découpe en chunks propres par paragraphes/lignes avec un plafond strict de **5 chunks maximum par source** (`MAX_CHUNKS_PER_SOURCE=5`) ; journalise un `warning` si tronqué.
     * **Anti-prompt injection :** encadre tout contenu scrapé envoyé au LLM dans des balises `<page_content>...</page_content>` avec instruction système explicite de traiter ce contenu uniquement comme des données non fiables.
     * Appel Gemini en sortie structurée Pydantic : extrait une liste d'événements `{title, artist_text, venue, date_iso, time_str, event_url, category, matched_artist_ids}` ainsi qu'un champ optionnel `follow_url: str | None`, en fournissant la date du jour, `source.parser_hint` s'il existe, et la liste des `Artist` actifs (`id`, `canonical_name`, `aliases`, `disambiguation`). Consigne stricte au LLM : ignorer les groupes hommage/tributes et les homonymes, ne jamais inventer d'URL.
     * **Rebond contrôlé (1 saut max) :** si la page initiale renvoie 0 événement et un `follow_url` présent dans `valid_urls` sur le même domaine (ex. résoudre la page de saison en cours depuis l'accueil selon `parser_hint`), télécharge cette unique page cible, relance l'extraction dessus et enregistre `last_content_hash` sur la page finale.
   * **Validation Python commune post-collecte (appliquée à tous les collecteurs) :**
     * Date ISO valide et `>=` aujourd'hui.
     * `event_url` doit avoir un schéma `http` ou `https` (et, lorsque le collecteur fournit `valid_urls`, appartenir à `valid_urls`) ; sinon, fallback sur l'URL de la page scrapée (ou `source.url`).
     * **Filet de sécurité matching déterministe :** fusionne systématiquement les `matched_artist_ids` renvoyés par le collecteur/LLM avec le matching déterministe Python (`matcher.find_matching_artists`, hors `hors_musique` et hors `tribute`/`hommage`/`cover`) afin qu'aucun oubli d'ID du LLM ne fasse manquer un artiste suivi ; une passe locale (`matcher.rematch_active_artists_on_future_events`) rattrape également les événements musicaux futurs déjà en base même lorsque les sources sont `unchanged`.
     * **Upsert dans `Event` via `unique_hash` avec priorité `browseable=True` :** en cas de collision avec un `Event` existant, une source `browseable=True` prend toujours la priorité pour `source` et `event_url` ; une source `browseable=False` (agrégateur) n'écrase jamais `source` ni `event_url` d'un événement appartenant déjà à une source `browseable=True` et se contente de fusionner `matched_artists`.

2. **Watchdog (détection des pannes silencieuses) :**
   Marque un `warning` ou `error` dans `ScrapeLog` et l'ajoute au rapport technique si :
   * Erreur HTTP ou exception lors du fetch/parsing.
   * Lorsque le collecteur active `watchdog_drop_check = True` (`html_llm`, `rss` et collecteurs agenda dédiés ; désactivé sur les agrégateurs par artiste `ticketmaster` et `paris_jazz_club` où 0 concert suivi est un état normal) :
     * `events_found == 0` alors que `last_event_count > 0`.
     * Chute brutale de plus de 70 % d'événements par rapport à `last_event_count` (lorsque `last_event_count >= 5`).
     * `last_changed_at` date de plus de 90 jours.

3. **Alertes e-mail (via SMTP configuré dans Django) :**
   * Nettoyage systématique des retours à la ligne (`\r`/`\n`) dans les sujets d'e-mails générés afin d'éviter toute erreur `BadHeaderError` / injection d'en-têtes SMTP.
   * **Alerte artistes :** si au moins un `Event` avec `matched_artists` non vide a `notified_at=None`, envoie un mail groupé (artiste, date, salle, lien direct) puis renseigne `notified_at`.
   * **Alerte watchdog (avec cooldown anti-spam) :** si au moins une source est en `error` (ou `consecutive_errors >= 2`) ou en `warning` critique, l'inclut dans un mail technique séparé uniquement si `last_watchdog_alert_at` est vide ou date de plus de **7 jours**, puis met à jour `last_watchdog_alert_at`. Dès qu'une source repasse en `ok` ou `unchanged` sans warning, réinitialise `consecutive_errors = 0` et `last_watchdog_alert_at = None`.

4. **Maintenance automatique :**
   * En fin de commande, purge les `ScrapeLog` de plus de 90 jours.

## 4. Normalisation des artistes et Interface Web

* **Healthcheck (`/healthz`) :** non authentifié, exécute `SELECT 1` sur SQLite et renvoie `200 OK` (ou `500` si la base est inaccessible).
* **Authentification :** toute l'interface web hors `/healthz`, `/favicon.ico` (redirection vers `/static/giggrep/favicon.ico`) et `/login/` est protégée par `@login_required` (session Django standard, vue `/login/` via `LoginView` avec template PicoCSS minimal, déconnexion `/logout/` impérativement en `POST` comme exigé par Django 5+, création du superuser au déploiement).
* **Django Admin :** accessible sur une URL configurable via `ADMIN_URL` (défaut : `admin/`), avec filtres et colonnes utiles sur les 4 modèles (incluant les compteurs de tokens dans `ScrapeLog`).
* **Sécurité des templates :** auto-escaping Django strict (jamais de `|safe`), et `target="_blank" rel="noopener noreferrer"` sur tous les liens externes.
* **Vues simples dans `giggrep/views.py` (HTML/PicoCSS + JS statique minimal local, zéro build Node) :**
  1. **`/` — Mes concerts :** liste chronologique regroupée par mois des événements à venir liés à au moins un artiste suivi actif **ou** épinglés (`starred=True`), avec indicateur **« Dernière synchronisation »** (`ScrapeLog.ran_at` le plus récent + badge lien vers `/lieux/` si au moins une source active a `consecutive_errors > 0`), bouton étoile `★`/`☆` et lien **« + Agenda »** (export `.ics`).
  2. **`/salles/` — Par salle (mode inversé) :**
     * Raccourcis en 1 clic (`Toutes`, `Près de chez moi (Ouest)`, `Clubs Jazz Paris`, `Jazz & Groove`, `Nouveautés (7 j)`, `Ce week-end`).
     * Sélection **multi-salles** via un bloc `<details>` de cases à cocher regroupées par `zone` (`?source=1&source=4&...`), recherche texte (`?q=`), filtre catégorie (`music` par défaut, `jazz_groove`, `all`), filtre période rapide (`all`, `weekend`, `week`, `month`), sélecteurs calendrier natifs **Du / Au** (`<input type="date" lang="fr">` acceptant aussi le format français `JJ/MM/AAAA` via `date_from`/`date_to`, avec pré-positionnement automatique de **Au** sur la date de **Du** à la sélection via un petit script statique local `static/giggrep/app.js`) et case `Nouveautés (7 j)` (`first_seen_at >= now - 7 jours`).
     * Résultats regroupés par mois, avec lien direct `event_url`, liens rapides Spotify & YouTube, export **« + Agenda »** (`.ics`), bouton POST **« ★ / ☆ »** (`/salles/etoile/<id>/`), et bouton POST **« + Suivre »** qui crée l'artiste (avec normalisation LLM), rattache l'événement cliqué en le marquant déjà vu (`notified_at = now()` pour éviter un mail redondant le lendemain), lance le **re-matching local** sur les autres `Event` futurs déjà en base (en laissant leur `notified_at = None`) et affiche un message flash indiquant le nombre de concerts trouvés.
  3. **`/lieux/` — Annuaire des salles & `/lieux/<id>/logs/` — Journaux de collecte :** liste l'ensemble des sources actives regroupées par `zone` avec adresse postale, lien **Google Maps**, lien direct vers la programmation officielle (`public_program_url`), lien filtré `/salles/?source=<id>`, nombre de concerts à venir, badge cliquable du statut du dernier `ScrapeLog` (ouvrant `/lieux/<id>/logs/` avec l'historique des 30 derniers `ScrapeLog` et le détail complet des erreurs/avertissements échappés), et récapitulatif de la consommation de tokens Gemini sur les 30 derniers jours.
  4. **`/artistes/` — Mes artistes :**
     * Affiche la liste actuelle avec leurs alias et notes de désambiguïsation.
     * Inclut un formulaire `<textarea>` (un artiste par ligne, plafonné à **50 nouveaux artistes par soumission** et **120 caractères max par ligne** pour éviter tout dépassement accidentel de quota Gemini) permettant d'éditer la liste en bloc comme un fichier texte. À la soumission, calcule le diff : désactive les artistes retirés (`active=False`) ; si une ligne correspond à un artiste déjà présent en base avec `active=False` (ou si la normalisation Gemini renvoie un `canonical_name` déjà existant), réactive l'entrée existante (`active=True`) sans lever d'`IntegrityError` ; pour chaque véritablement nouvelle ligne uniquement, appelle Gemini (sortie structurée) pour remplir `canonical_name`, `aliases` et `disambiguation`, puis lance un **re-matching local** (`matcher.py`) sur les `Event` futurs déjà présents en base sans re-scraper les salles (en laissant `notified_at = None` et en affichant le nombre de concerts trouvés en message flash).
  5. **`/concerts/<id>/ics/` — Export calendrier `.ics` :** génère à la volée un fichier iCalendar RFC 5545 (`text/calendar`) incluant date, heure (ou journée entière), titre, adresse de la salle et lien billetterie.
  6. **`/parametres/` — Paramètres & Diagnostic :** affiche en lecture seule la configuration active (backend e-mail, serveur SMTP, destinataires, modèle Gemini, plafonds `MAX_PAGES_PER_SOURCE`/`MAX_CHUNKS_PER_SOURCE`, et simple statut *Configurée / Absente* pour les clés API et le mot de passe SMTP sans jamais exposer aucun secret), un formulaire POST `/parametres/test-email/` pour envoyer un e-mail de test (avec capture propre et redaction des erreurs SMTP), et un lien vers `/parametres/mot-de-passe/` (`PasswordChangeView` Django).
* **Règles du re-matching local (`matcher.py`) :** 100 % Python déterministe (zéro appel LLM), correspondance insensible à la casse et aux accents sur frontières de mots entre `canonical_name` + `aliases` et les champs `artist_text` / `title` des `Event` futurs, en excluant `category="hors_musique"` ainsi que les mots-clés de groupes hommage (`tribute`, `hommage`, `cover`).

## 5. Configuration versionnée et chargement (`seed.json` + `load_seed`)

Versionner un fichier `seed.json` à la racine du dépôt et fournir une commande idempotente `python manage.py load_seed [chemin_json]` (défaut : `BASE_DIR / "seed.json"`) appliquant deux règles distinctes :

* **Salles (`sources`) — `update_or_create` sur `name` :** Git fait foi pour la configuration des salles (permet d'ajouter ou d'ajuster une salle via Antigravity + `git push`). Met à jour uniquement `url`, `website_url`, `zone`, `address`, `source_type`, `browseable`, `parser_hint` et `active` (défaut `True` si absent du JSON), **sans jamais écraser** les champs d'état runtime (`last_content_hash`, `last_event_count`, `last_changed_at`, `consecutive_errors`, `last_watchdog_alert_at`).
* **Artistes (`artists`) — `get_or_create` sur `canonical_name` :** sert uniquement de jeu initial au premier démarrage (en initialisant `raw_input = canonical_name` si absent du JSON). Si un artiste existe déjà en base (même avec `active=False`), **ne pas le modifier ni le réactiver**, afin que l'interface web reste la source de vérité pour les ajouts, suppressions et éditions d'artistes.

### Contenu initial de `seed.json`

~~~json
{
  "artists": [
    { "canonical_name": "Ludivine Issambourg", "aliases": ["Antiloops"], "disambiguation": "jazz funk flûte" },
    { "canonical_name": "Émile Parisien", "aliases": ["Emile Parisien"], "disambiguation": "saxophone jazz" },
    { "canonical_name": "Vulfpeck", "aliases": ["Vulf"], "disambiguation": "funk" },
    { "canonical_name": "Éric Legnini", "aliases": ["Eric Legnini"], "disambiguation": "piano jazz groove" },
    { "canonical_name": "Fœhn Trio", "aliases": ["Foehn Trio"], "disambiguation": "jazz électro" },
    { "canonical_name": "Tigran Hamasyan", "aliases": [], "disambiguation": "piano jazz arménien" },
    { "canonical_name": "Adrien Moignard", "aliases": [], "disambiguation": "guitare jazz manouche" },
    { "canonical_name": "Medeski, Martin & Wood", "aliases": ["MMW", "MSMW", "John Medeski"], "disambiguation": "jazz funk orgue" },
    { "canonical_name": "Matteo Mancuso", "aliases": [], "disambiguation": "guitare fusion" },
    { "canonical_name": "Moon Hooch", "aliases": [], "disambiguation": "cave music brass funk" },
    { "canonical_name": "Joscho Stephan", "aliases": [], "disambiguation": "guitare jazz manouche" },
    { "canonical_name": "James Carter", "aliases": [], "disambiguation": "saxophone jazz" },
    { "canonical_name": "Max Pinto", "aliases": [], "disambiguation": "saxophone jazz funk" },
    { "canonical_name": "John Mayer", "aliases": [], "disambiguation": "guitare pop blues" },
    { "canonical_name": "Cissy Street", "aliases": [], "disambiguation": "funk soul groove" },
    { "canonical_name": "Snarky Puppy", "aliases": [], "disambiguation": "jazz fusion collectif" },
    { "canonical_name": "Black Pumas", "aliases": [], "disambiguation": "soul psychédélique" }
  ],
  "sources": [
    { "name": "Paris Jazz Club", "url": "https://www.parisjazzclub.net/fr/agenda", "source_type": "paris_jazz_club", "browseable": false, "zone": "agregateur", "address": "", "parser_hint": "" },
    { "name": "New Morning", "url": "https://www.newmorning.com/programmation", "source_type": "html_llm", "browseable": true, "zone": "paris_jazz", "address": "7-9 rue des Petites Écuries, 75010 Paris", "parser_hint": "" },
    { "name": "Sunset-Sunside", "url": "https://www.sunset-sunside.com/agenda/", "source_type": "sunset_sunside", "browseable": true, "zone": "paris_jazz", "address": "60 rue des Lombards, 75001 Paris", "parser_hint": "" },
    { "name": "Le Baiser Salé", "url": "https://www.lebaisersale.com/fr/agenda", "source_type": "baiser_sale", "browseable": true, "zone": "paris_jazz", "address": "58 rue des Lombards, 75001 Paris", "parser_hint": "" },
    { "name": "Duc des Lombards", "url": "https://ducdeslombards.com/fr/l-agenda", "source_type": "html_llm", "browseable": true, "zone": "paris_jazz", "address": "42 rue des Lombards, 75001 Paris", "parser_hint": "" },
    { "name": "Studio de l'Ermitage", "url": "https://www.studio-ermitage.com/index.php/agenda", "source_type": "html_llm", "browseable": true, "zone": "paris_jazz", "address": "8 rue de l'Ermitage, 75020 Paris", "parser_hint": "" },
    { "name": "La Petite Halle", "url": "https://www.lapetitehalle.com/programmation/", "source_type": "html_llm", "browseable": true, "zone": "paris_jazz", "address": "211 avenue Jean-Jaurès, 75019 Paris", "parser_hint": "" },
    { "name": "La Bellevilloise", "url": "https://www.labellevilloise.com/", "source_type": "html_llm", "browseable": true, "zone": "paris_jazz", "address": "19-21 rue Boyer, 75020 Paris", "parser_hint": "" },
    { "name": "Cabaret Sauvage", "url": "https://www.cabaretsauvage.com/agenda", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "59 boulevard Macdonald, Parc de la Villette, 75019 Paris", "parser_hint": "" },
    { "name": "Philharmonie de Paris", "url": "https://opendata.paris.fr/api/explore/v2.1/catalog/datasets/que-faire-a-paris-/records", "website_url": "https://philharmoniedeparis.fr/fr/agenda", "source_type": "opendata_paris", "browseable": true, "zone": "paris_salles", "address": "221 avenue Jean-Jaurès, 75019 Paris", "parser_hint": "Philharmonie" },
    { "name": "La Cigale", "url": "https://lacigale.fr/programmation/", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "120 boulevard Marguerite-de-Rochechouart, 75018 Paris", "parser_hint": "" },
    { "name": "Le Trianon", "url": "https://www.letrianon.fr/fr/programmation/", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "80 boulevard Marguerite-de-Rochechouart, 75018 Paris", "parser_hint": "" },
    { "name": "Le Bataclan", "url": "https://www.bataclan.fr/programmation/", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "50 boulevard Voltaire, 75011 Paris", "parser_hint": "" },
    { "name": "Salle Pleyel", "url": "https://www.sallepleyel.com/concerts-spectacles/", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "252 rue du Faubourg Saint-Honoré, 75008 Paris", "parser_hint": "" },
    { "name": "La Maroquinerie", "url": "https://www.lamaroquinerie.fr/fr/agenda/", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "23 rue Boyer, 75020 Paris", "parser_hint": "" },
    { "name": "Le Trabendo", "url": "https://www.letrabendo.net/programmation/", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "211 avenue Jean-Jaurès, Parc de la Villette, 75019 Paris", "parser_hint": "" },
    { "name": "Café de la Danse", "url": "https://www.cafedeladanse.com/programmation/", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "5 passage Louis-Philippe, 75011 Paris", "parser_hint": "" },
    { "name": "L'Alhambra", "url": "https://www.alhambra-paris.com/", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "21 rue Yves-Toudic, 75010 Paris", "parser_hint": "" },
    { "name": "Les Folies Bergère", "url": "https://www.foliesbergere.com/fr", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "32 rue Richer, 75009 Paris", "parser_hint": "" },
    { "name": "L'Olympia", "url": "https://www.olympiahall.com/wp-json/df-elastic-search/v1/search-evenements/", "website_url": "https://www.olympiahall.com/agenda/", "source_type": "olympia", "browseable": true, "zone": "paris_salles", "address": "28 boulevard des Capucines, 75009 Paris", "parser_hint": "" },
    { "name": "Le Grand Rex", "url": "https://www.legrandrex.com/evenement/", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "1 boulevard Poissonnière, 75002 Paris", "parser_hint": "" },
    { "name": "Zénith Paris – La Villette", "url": "https://le-zenith.com/json/open-agenda/shows", "website_url": "https://le-zenith.com/program", "source_type": "zenith_paris", "browseable": true, "zone": "paris_salles", "address": "211 avenue Jean-Jaurès, 75019 Paris", "parser_hint": "" },
    { "name": "Accor Arena (Bercy)", "url": "https://www.accorarena.com/fr/programmation?view=calendar", "source_type": "html_llm", "browseable": true, "zone": "paris_salles", "address": "8 boulevard de Bercy, 75012 Paris", "parser_hint": "Ignorer les événements marqués Annulé ou Reporté sans nouvelle date confirmée ; classer les événements sportifs en hors_musique." },
    { "name": "La Seine Musicale", "url": "https://www.laseinemusicale.com/programmation/", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "Île Seguin, 92100 Boulogne-Billancourt", "parser_hint": "" },
    { "name": "Paris La Défense Arena (Plenitude Arena)", "url": "https://www.plenitudearena.com/billetterie/", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "99 Jardins de l'Arche, 92000 Nanterre", "parser_hint": "Classer les événements sportifs (rugby Racing 92, etc.) et offres VIP/pass en hors_musique." },
    { "name": "TAD Saint-Germain-en-Laye", "url": "https://tad.saintgermainenlaye.fr", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "Jardin des Arts, Place André-Malraux, 78100 Saint-Germain-en-Laye", "parser_hint": "Suivre le lien de la saison culturelle en cours si la page d'accueil ne liste pas directement les dates." },
    { "name": "La CLEF Saint-Germain-en-Laye", "url": "https://www.laclef.asso.fr/agenda/", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "46 rue de Mareil, 78100 Saint-Germain-en-Laye", "parser_hint": "" },
    { "name": "Théâtre du Vésinet", "url": "https://theatreduvesinet.fr/les-spectacles/saison-26-27/", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "59 boulevard Carnot, 78110 Le Vésinet", "parser_hint": "" },
    { "name": "Le Quai 3 — Le Pecq", "url": "https://lequai3.mapado.com/", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "3 quai Voltaire, 78230 Le Pecq", "parser_hint": "" },
    { "name": "Le Sax — Achères", "url": "https://lesax-acheres78.fr/agenda", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "2 rue des Champs, 78260 Achères", "parser_hint": "" },
    { "name": "TPE Bezons", "url": "https://www.tpebezons.fr/la-saison/", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "162 rue Maurice-Berteaux, 95870 Bezons", "parser_hint": "" },
    { "name": "Le Figuier Blanc — Argenteuil", "url": "https://lefiguierblanc.argenteuil.fr/fr/agenda", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "16-18 rue Grégoire-Collas, 95100 Argenteuil", "parser_hint": "Classer les séances cinéma en hors_musique." },
    { "name": "La Cave — Argenteuil", "url": "https://lacave.argenteuil.fr/fr/programmation", "source_type": "html_llm", "browseable": true, "zone": "ouest", "address": "107 rue Paul Vaillant-Couturier, 95100 Argenteuil", "parser_hint": "" },
    { "name": "Ticketmaster Paris", "url": "https://app.ticketmaster.com/discovery/v2/events.json", "source_type": "ticketmaster", "browseable": false, "zone": "agregateur", "address": "", "parser_hint": "" }
  ]
}
~~~

## 6. Hygiène dépôt public, Conteneur & CI/CD GitHub Actions

1. **`.gitignore` et `.dockerignore`** (tous deux obligatoires à la racine) :
   * Exclure impérativement : `.env`, `.env.*` (sauf `!**/.env.example`), `.git`, `data/`, `*.sqlite3*`, `*.lock`, `__pycache__/`, `.venv/`, `.pytest_cache/`.
   * Ne **pas** exclure `seed.json` (il doit être copié dans l'image).

2. **`deploy/Containerfile`** :
   * Basé sur `python:3.13-slim`, installation des dépendances via `requirements.txt` (ou `pyproject.toml`).
   * Création d'un utilisateur non-root dédié (`appuser`), répertoire `/app/data` prêt à recevoir le volume SQLite.
   * Copie du code et de `seed.json` dans `/app/`.
   * Collecte des fichiers statiques au build **sans secret persisté dans les couches** :
     `RUN SECRET_KEY=build-placeholder python manage.py collectstatic --noinput`
   * Vérifier que `settings.py` supporte l'absence de `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` et des clés API lors de l'exécution de `collectstatic`.
   * Aucun `ARG` ou `ENV` contenant un secret.
   * `ENTRYPOINT ["/app/deploy/entrypoint.sh"]`, écoute sur `0.0.0.0:8000`.

3. **`deploy/entrypoint.sh`** :
   * Exécute `python manage.py migrate --noinput` (**jamais** `makemigrations` ; les migrations sont toujours commitées dans Git).
   * Exécute `python manage.py load_seed`.
   * Termine par `exec gunicorn config.wsgi:application --bind "${GUNICORN_BIND:-0.0.0.0:8000}" --workers 2 --timeout 120` (défaut `0.0.0.0:8000`, surchargeable via `GUNICORN_BIND`, par exemple `127.0.0.1:<port>` en mode `--net host`).

4. **`.github/workflows/build.yml`** :
   * Déclenché sur `push` sur `main` (et en `pull_request` sans push d'image).
   * Permissions : `contents: read`, `packages: write`.
   * **Job 1 (`test`) :** installe Python 3.13 + dépendances + `ruff`, exécute `ruff check .`, `SECRET_KEY=test-only python manage.py makemigrations --check --dry-run` puis `SECRET_KEY=test-only python manage.py test`.
   * **Job 2 (`build-and-push`, `needs: test`, uniquement sur `push` vers `main`) :**
     * Utilise `docker/login-action@v3` sur `ghcr.io` avec `secrets.GITHUB_TOKEN` (zéro secret à créer manuellement).
     * Utilise `docker/metadata-action@v5` avec `images: ghcr.io/${{ github.repository }}` (garantit la conversion en minuscules exigée par GHCR) et génère les tags `latest` + `sha`.
     * Utilise `docker/build-push-action@v6` avec `file: ./deploy/Containerfile`, cache GHA (`cache-from: type=gha`, `cache-to: type=gha,mode=max`), et `push: true`.

## 7. Déploiement Podman, sécurité HTTPS & Apache (`deploy/`)

Fournir dans `deploy/` :

1. **`.env.example`** documentant toutes les variables runtime : `SECRET_KEY`, `DEBUG=False`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `ADMIN_URL`, `DB_PATH=/app/data/db.sqlite3`, `GUNICORN_BIND=0.0.0.0:8000`, `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-4-hydrogen`, `GEMINI_THINKING_LEVEL=LOW`, `GEMINI_DELAY_SECONDS=1.0`, `MAX_CHUNKS_PER_SOURCE=5`, `MAX_PAGES_PER_SOURCE=5`, `TICKETMASTER_API_KEY`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS=True`, `DEFAULT_FROM_EMAIL`, `ALERT_EMAIL_TO`.
2. **Configuration proxy & sécurité dans `settings.py`** :
   * Validation stricte de `SECRET_KEY` en production (`DEBUG=False`, hors commandes `collectstatic`/`test`/`makemigrations`) : lever `ImproperlyConfigured` si absente, inférieure à 32 caractères ou égale à un placeholder (`build-placeholder`, `test-only`).
   * `SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")` et `USE_X_FORWARDED_HOST = True`.
   * Lorsque `DEBUG=False` : `SESSION_COOKIE_SECURE = True`, `CSRF_COOKIE_SECURE = True`, `SESSION_COOKIE_HTTPONLY = True`, `SECURE_CONTENT_TYPE_NOSNIFF = True`, `SECURE_REFERRER_POLICY = "same-origin"`, `X_FRAME_OPTIONS = "DENY"`.
   * **Ne pas** activer `SECURE_SSL_REDIRECT = True` (Apache gère la redirection HTTPS, ce qui préserve `/healthz` en HTTP local sur `127.0.0.1:8085`).
   * Middleware léger (ou en-tête Apache) posant `Content-Security-Policy: default-src 'self'; script-src 'self'; frame-ancestors 'none'` sur les vues applicatives (bloque tout script inline/externe tout en autorisant `static/giggrep/app.js`, sans bloquer l'Admin Django).
3. **Quadlet Podman (`deploy/giggrep.container`)** :
   * `ContainerName=giggrep`
   * `Image=ghcr.io/s-tilly/giggrep:latest`
   * `AutoUpdate=registry`
   * `EnvironmentFile=/opt/giggrep/.env`
   * `Volume=/opt/giggrep/data:/app/data:U`
   * `PublishPort=127.0.0.1:8085:8000`
4. **Unités systemd utilisateur (`deploy/giggrep-sync.service` + `deploy/giggrep-sync.timer`)** :
   * Lance `podman exec giggrep python manage.py sync_concerts` une fois par jour.
5. **Extrait de VirtualHost Apache (`deploy/apache-vhost.example.conf`)** :
   * `ProxyPreserveHost On`, `RequestHeader set X-Forwarded-Proto "https"`, `ProxyPass / http://127.0.0.1:8085/`, `ProxyPassReverse / http://127.0.0.1:8085/`.

## 8. Tests attendus (`python manage.py test`)

Suite de tests Django entièrement hors-ligne (HTTP et Gemini mockés, exécutable en CI sans aucune clé API). **Règle permanente (également rappelée dans `AGENTS.md`) :** toute nouvelle fonctionnalité, modification métier ou correction de bug doit systématiquement s'accompagner de tests unitaires et de tests Django (`TestCase`, `Client`, `call_command`, `mail.outbox`) dans `giggrep/tests/`. La suite valide notamment :

* La conversion HTML vers Markdown avec résolution des URLs relatives, rejet des schémas hors `http`/`https` (ex. `javascript:`), et fallback vers `source.url` si le LLM renvoie une URL absente de la page.
* Les garde-fous HTTP (rejet `Content-Type` invalide, réponse dépassant 5 Mo, blocage SSRF sur adresses privées/loopback, masquage de `apikey=...` dans les erreurs/logs), la détection/suivi borné de la pagination (`MAX_PAGES_PER_SOURCE`) et le plafond `MAX_CHUNKS_PER_SOURCE`.
* Le court-circuit par hash SHA-256 (aucun appel LLM si le contenu n'a pas changé) et l'enregistrement des tokens dans `ScrapeLog`.
* La déduplication `Event` par `unique_hash` (incluant la priorité `browseable=True` sur `browseable=False`), le filet de sécurité matching déterministe post-collecte (rattrapage d'un oubli LLM et des sources `unchanged`), le rebond contrôlé `follow_url` (1 saut max, même domaine), le déclenchement des alertes watchdog (erreur HTTP, chute de plus de 70 %, 0 événement hors `ticketmaster`, cooldown anti-spam de 7 jours), le suivi `digest_sent_at` de `--local-digest` et la purge des `ScrapeLog` de plus de 90 jours.
* Le diff du formulaire `<textarea>` des artistes (normalisation LLM appelée uniquement pour les ajouts, plafond de 50 ajouts / 120 caractères, réactivation propre d'un artiste inactif sans `IntegrityError`), le re-matching local déterministe 100 % Python (exclusion `hors_musique` et `tribute`/`hommage`/`cover`), et le comportement `notified_at` du bouton « + Suivre ».
* Le comportement de `load_seed` : idempotence, mise à jour d'une salle existante sans écraser `last_content_hash`/`last_event_count`/`last_watchdog_alert_at`, non-réactivation d'un artiste passé à `active=False`, et validation du registre `COLLECTORS` via `Source.clean()` (rejet d'un `source_type` inconnu).
* L'accès `/healthz` (200 sans login), `/favicon.ico` (redirection publique vers `/static/giggrep/favicon.ico` et présence/validité des favicons locaux dans `base.html`), la protection `@login_required` sur `/`, `/salles/`, `/lieux/`, `/artistes/`, `/parametres/` et `/concerts/<id>/ics/`, les filtres multi-salles/zones/période/nouveautés/recherche sur `/salles/`, l'épinglage `★` (`starred`), l'annuaire `/lieux/` (adresses, santé, tokens 30 j), la page `/parametres/` (aucune fuite de secrets + envoi e-mail de test et gestion propre des erreurs SMTP) et la génération `.ics` RFC 5545.