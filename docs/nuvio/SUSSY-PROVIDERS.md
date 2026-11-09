# sussy-code/providers: liveness check (2026-10-26)

Repository: https://github.com/sussy-code/providers, default branch `dev` at `b53ad8a`. It is a fork of `@movie-web/providers` 2.3.0 (TypeScript, MIT license).
**Last commit: 2025-01-30, about 21 months before this check.**

Method: same boundary as [NUVIO-AUDIT.md](NUVIO-AUDIT.md). For each enabled source I made only the *first* lookup request its scraper makes (a search page or id page), plus the title page where the scraper's next step depends on it. I followed no embed or stream links and ran none of the repo's code. Controls: Oppenheimer and Dune: Part Two. Hindi: Dangal, 3 Idiots, Chhichhore, Masaan, Laapataa Ladies, Sholay. Evidence and scripts: `evidence\sussy\`. In `first-request-probe.json`, the HDRezka and FshareTV "no match" rows come from my own probe bugs: HDRezka sends gzip unasked, and my FshareTV regex was wrong. The table below uses the corrected re-checks from `mwpeek2.py`.

## Registry (source code)

- `src\providers\all.ts` registers 32 sources and 33 embeds. Only **10 sources** and 25 embeds are enabled (`disabled` is unset or false). 22 sources were already disabled by the maintainer.
- Hindi relevance: only AutoEmbed has Hindi/Tamil/Telugu/Bengali embeds, and all four are `disabled: true` (`src\providers\embeds\autoembed.ts`). The destructuring at the bottom of that file also binds the Tamil, Telugu and Bengali scrapers to the wrong names.
- EE3 logs in with a username and password hard-coded in `src\providers\sources\ee3\common.ts`. I did not test it; using a shared account is outside the boundary.

## Enabled sources, tested 2026-10-26

| Source | Language | First request | Result |
|---|---|---|---|
| autoembed (autoembed.cc) | EN (Hindi embeds disabled) | `/embed/player.php?id=<tmdb>` | **Dead**: NXDOMAIN on the system resolver, 1.1.1.1 and 8.8.8.8 |
| warezcdn (embed.warezcdn.link) | PT-BR | `/filme/<imdb>` | **Dead**: NXDOMAIN everywhere, including `warezcdn.link` |
| soapertv (soaper.live) | EN | `/search.html` | **Dead**: "This domain is for sale" page |
| mp4hydra (mp4hydra.org) | EN | `/search` | **Down**: "Mp4Hydra - Back soon" page, intermittent TLS resets |
| tugaflix (tugaflix.best) | PT | `/filmes/?s=` | **Broken**: self-signed TLS certificate |
| ridomovies (ridomovies.tv) | EN | `/core/api/search` | **Blocked**: HTTP 403 Cloudflare challenge on every request |
| vidsrcsu (vidsrc.su) | EN | `/embed/movie/<tmdb>` | **Broken**: same 3.6 KB JavaScript app shell for every id; 0 of the `label: 'Server N', url: …` entries the scraper's regex requires |
| hdrezka (hdrezka.ag) | RU (original + subtitles only via translator 238) | `/engine/ajax/search.php` | Search works (lists Dangal, 3 Idiots, Masaan, Sholay, Oppenheimer; not Chhichhore or Laapataa Ladies). **But** title pages redirect to hdrezka-home.tv and serve a JS anti-bot challenge, so the scraper's next step (`getTranslatorId`) finds nothing and fails |
| fsharetv (fsharetv.co) | EN (subtitle-learning site) | `/search?q=` | **Alive** with intermittent TLS resets (1–2 tries). Lists Dangal and 3 Idiots (with IMDb ids); not Masaan. A search for Oppenheimer did not return Oppenheimer. Later steps untested |
| ee3 (ee3.me) | EN | login | Homepage answers; not tested (shared credentials); `rips.cc` alternate has a bad certificate |

**Summary:** of 10 enabled sources, 3 have no DNS or no site, 2 are down or have a broken certificate, 3 are blocked by anti-bot pages or changed beyond what the scraper parses, 1 passes its first step (FshareTV), and 1 was not tested (EE3). None is a Hindi source.

## Verdict

**Not worth using.** It is effectively unmaintained and most enabled sources are dead or blocked. It offers nothing for Hindi films beyond what MovieBox already has, and its quality labels come from the sites, the same as everywhere else. The only reusable idea, HDRezka's "Original + subtitles" translator, is blocked by an anti-bot challenge for a non-browser client. It does not change the recommendation in NUVIO-AUDIT.md.
