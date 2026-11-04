# Movie-first catalog: research and direction

Research recorded 2026-11-05. This is a proposed design, not implemented integration.

- Use stable local work IDs; releases are playback sources, not work identities.
  A collection release can link to several works through physical files/disc titles.
- TMDB is the preferred enrichment candidate for Russian titles, synopses, posters,
  and general movie images. Translation and rare/amateur-film coverage is incomplete.
  Developer API is free for noncommercial use with required attribution; commercial
  use has separate terms. Daily ID exports are not full metadata/image dumps.
- Wikidata provides CC0 structured metadata and cross-identifiers; it is not a
  complete Russian synopsis/poster library. IMDb noncommercial datasets help match
  titles, years, creators and episodes but do not include posters or plot summaries.
- Keep unmatched releases visible as local provisional cards with tracker metadata.
  No forced fuzzy-title merges. Match external IDs first, then corroborated title,
  year and director; preserve evidence/confidence and history when linking later.
- Movie poster/synopsis/gallery should stay stable across source changes. Screenshots
  demonstrating quality belong to the selected release; TMDB artwork is not a
  screenshot of that encode. Persist provenance and useful prior cached metadata.
- Enrichment runs proactively on MCore, independently of opening cards. MApp renders
  its local persisted card immediately and applies stored server updates in background.

Sources checked:
- https://developer.themoviedb.org/docs/faq
- https://developer.themoviedb.org/docs/languages
- https://developer.themoviedb.org/docs/daily-id-exports
- https://developer.themoviedb.org/reference/movie-images
- https://www.wikidata.org/wiki/Wikidata:Licensing
- https://developer.imdb.com/non-commercial-datasets/
