# GigGrep

> 🇬🇧 [English version available in README.md](README.md)

> **Note :** Ce projet est **vibecodé avec Antigravity + Gemini** à partir d'une spécification technique évolutive ([SPEC.md](SPEC.md)).

**GigGrep** est une application personnelle de veille concerts en Île-de-France, déployée dans un conteneur Podman unique.

## Fonctionnalités

1. **Veille multi-sources (34 sources Paris & Île-de-France) :** surveille des salles et agrégateurs configurables via un registre léger de collecteurs (`html_llm` par conversion HTML→Markdown + extraction structurée Gemini avec pagination bornée, flux `rss` natifs, collecteurs dédiés zéro token pour `opendata_paris` / Philharmonie, `sunset_sunside`, `baiser_sale`, `olympia`, `zenith_paris`, `paris_jazz_club`, et API `ticketmaster` optionnelle).
2. **Alertes e-mail & agenda personnel (`/`) :** envoie un e-mail groupé dès qu'un artiste suivi est programmé, affiche vos concerts suivis et épinglés (`★`) regroupés par mois avec un indicateur de dernière synchronisation, l'export **`.ics` en 1 clic**, une alerte Watchdog (cooldown anti-spam 7 jours) et un récapitulatif optionnel `--local-digest`.
3. **Vue inversée « Par salle » (`/salles/`) :** sélection **multi-salles** par zone (*Ouest parisien*, *Paris — Clubs Jazz*, *Paris — Salles de concerts*), raccourcis en 1 clic (*Près de chez moi*, *Clubs Jazz*, *Jazz & Groove*, *Nouveautés 7 j*, *Ce week-end*), sélecteurs calendrier **Du / Au** (saisie directe format français `JJ/MM/AAAA`), recherche texte, liens Spotify / YouTube, export **« + Agenda » (`.ics`)**, épinglage ponctuel **« ★ »** et bouton **« + Suivre »** avec re-matching local immédiat.
4. **Annuaire des lieux & logs cliquables (`/lieux/` & `/lieux/<id>/logs/`) :** liste toutes les salles regroupées par zone avec adresses complètes, liens Google Maps, liens directs vers la programmation officielle, badges de statut cliquables affichant les 30 derniers `ScrapeLog` (avec le détail complet des erreurs) et suivi de consommation de tokens Gemini sur 30 jours.
5. **Paramètres & diagnostic e-mail (`/parametres/`) :** aperçu lecture seule de la configuration active (sans jamais exposer aucun secret), bouton **« Envoyer un e-mail de test »** pour vérifier SMTP et changement de mot de passe du compte.

## Stack & Architecture

- **Backend :** Python 3.13, Django 5.2 LTS (`config/` + `giggrep/`), SQLite (`IMMEDIATE` + `WAL`), Gunicorn + WhiteNoise.
- **LLM :** SDK officiel `google-genai` (`gemini-4-hydrogen` par défaut, `ThinkingConfig(thinking_level="LOW")`, sorties structurées Pydantic strictes, sans tool calling).
- **Collecte :** `httpx`, `beautifulsoup4`, `markdownify`, `feedparser` (avec garde-fou SSRF, plafond 5 Mo, court-circuit SHA-256 et masquage des secrets dans les logs).
- **Interface :** Templates Django classiques + PicoCSS vendored en local + JS statique minimal local (CSP strict `script-src 'self'`, zéro script inline, zéro build Node).

Consultez [SPEC.md](SPEC.md) pour la spécification technique complète.

## Tests en local (uniquement via conteneur Podman)

Les tests et l'exécution locale se font **exclusivement via Podman** (environnement Python 3.13 identique à la production, sans installation Python directe sur la machine hôte).

### 1. Construire l'image locale

```bash
podman build -f deploy/Containerfile -t giggrep:local .
```

### 2. Préparer un fichier `.env` local

```bash
cp deploy/.env.example .env.local
chmod 600 .env.local
```

Ajustez `.env.local` pour les tests locaux :
- Passez `DEBUG=True` (les e-mails s'affichent alors sur `stdout` si `EMAIL_HOST` est vide).
- Définissez `ALLOWED_HOSTS=127.0.0.1,localhost`.
- Renseignez votre `GEMINI_API_KEY` (et éventuellement `TICKETMASTER_API_KEY`).

### 3. Lancer le conteneur en local

```bash
mkdir -p ./data
podman run -d --name giggrep-local \
  --env-file ./.env.local \
  -v ./data:/app/data:U \
  -p 127.0.0.1:8085:8000 \
  giggrep:local
```

### 4. Créer le compte administrateur et tester

```bash
# Créer le superuser initial
podman exec -it giggrep-local python manage.py createsuperuser

# Vérifier le healthcheck
curl -fsS http://127.0.0.1:8085/healthz

# Tester la collecte sur une seule salle sans envoyer d'e-mail
podman exec giggrep-local python manage.py sync_concerts --source "New Morning" --dry-run
```

Ouvrez ensuite `http://127.0.0.1:8085/` dans votre navigateur.

### 5. Lancer la suite de tests hors-ligne dans Podman

```bash
podman run --rm --entrypoint "" -e SECRET_KEY=test-only giggrep:local \
  python manage.py test
```

## Déploiement en production (Quadlet Podman + Apache)

Les images sont construites et publiées automatiquement par GitHub Actions sur `ghcr.io/s-tilly/giggrep:latest` à chaque push sur `main`.

1. **Préparer les répertoires et le `.env` sur le serveur :**
   ```bash
   mkdir -p /opt/giggrep/data
   cp deploy/.env.example /opt/giggrep/.env
   chmod 600 /opt/giggrep/.env
   ```
   Renseignez une `SECRET_KEY` aléatoire forte (>= 32 caractères), `DEBUG=False`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `GEMINI_API_KEY` et vos paramètres SMTP.

2. **Installer le Quadlet Podman et le timer systemd quotidien :**
   - Copiez `deploy/giggrep.container` dans `~/.config/containers/systemd/` (ou `/etc/containers/systemd/`).
   - Copiez `deploy/giggrep-sync.service` et `deploy/giggrep-sync.timer` dans `~/.config/systemd/user/`.
   - Rechargez et activez :
     ```bash
     systemctl --user daemon-reload
     systemctl --user start giggrep.service
     systemctl --user enable --now giggrep-sync.timer
     ```

3. **Créer le superuser initial :**
   ```bash
   podman exec -it giggrep python manage.py createsuperuser
   ```

4. **Configurer le reverse proxy Apache :** adaptez `deploy/apache-vhost.example.conf` avec votre nom de domaine et votre certificat TLS.

## Commandes CLI

Toutes les commandes s'exécutent dans le conteneur via `podman exec giggrep ...` :

- `python manage.py load_seed [chemin]` — synchronise de façon idempotente les salles depuis `seed.json` (sans écraser les compteurs runtime) et charge les artistes initiaux sans réactiver ceux désactivés.
- `python manage.py sync_concerts [--force] [--source <id|nom>] [--dry-run] [--local-digest]` — collecte les sources actives, exécute le Watchdog, envoie les alertes/digests et purge les `ScrapeLog` de plus de 90 jours.

## Licence

Voir [LICENSE](LICENSE).
