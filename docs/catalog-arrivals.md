# New releases on tracker listing pages

The existing MCore catalog workers run this job, including after a service
restart. No additional solver, credentials or cron process is needed.
`archive_watch` references the canonical `sync_jobs` row. Both ways of visiting
a page share the same deadline, success timestamp, retry state and provider
admission. New sections join the watch as soon as their first page is queued.

One in three eligible catalog turns checks for overdue fronts. The other turns
are available to full discovery, detail, search and maintenance work. Popular
and ordinary sections alternate, with a slot for overflow. The normal archive
worker can also satisfy an overdue front. Nominal minimum time between
successful visits with the default six-hour archive refresh:

* Kinozal: 10 minutes.
* RuTracker: 30 minutes for popular sections and sections with newly discovered
  releases on the last check; 4 hours for other populated sections.
* Empty and non-video RuTracker sections retain the weekly schedule.

These are eligibility times, not guarantees. Backlogs, foreground requests,
provider cooldowns, quota and authentication failures can delay visits.
If the tail of a page is unfamiliar, follow the advertised adjacent page,
up to three additional pages per scan. Other pagination links still join the
normal archive queue. This is not a chronological feed: old topics may be
bumped, and deep scanning is still necessary.

The authenticated sync snapshot includes `arrivals`: fronts, pending overflow,
ready pages, retries, successful front checks, last success and `new_24h`.
The latter counts releases newly added to this server from watched pages,
not publication dates, distinct movies or completed inventories.
`fresh_releases` retains priority hints for one day; expiry never removes
the release or its regular detail and file jobs. A bounded recent subset gets
dedicated detail and source turns, respecting existing retry and provider holds.
