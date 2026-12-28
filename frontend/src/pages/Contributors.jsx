import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { GitMerge, Medal, Search, Users } from "lucide-react";
import api from "../api/axiosClient";

const pageSize = 10;
const medals = [
  ["Gold", "bg-amber-100 text-amber-900"],
  ["Silver", "bg-slate-200 text-slate-800"],
  ["Bronze", "bg-orange-100 text-orange-900"],
];
const panel =
  "rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)]";
const button =
  "rounded-lg border border-[var(--border-color)] px-3 py-2 text-sm font-semibold hover:bg-[var(--bg-secondary)] disabled:opacity-50";

function Avatar({ login, url }) {
  const [failed, setFailed] = useState(false);
  if (!url || failed) {
    return (
      <span
        aria-hidden
        className="grid size-8 shrink-0 place-items-center rounded-full bg-[var(--bg-secondary)] text-[var(--primary)]"
      >
        {login[0].toUpperCase()}
      </span>
    );
  }
  return (
    <img
      src={url}
      alt=""
      width={32}
      height={32}
      loading="lazy"
      className="size-8 shrink-0 rounded-full object-cover"
      referrerPolicy="no-referrer"
      onError={() => setFailed(true)}
    />
  );
}

function Rankings({ rows }) {
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const query = search.trim().toLowerCase().replace(/^@/, "");
  const matches = rows
    .map((row, i) => ({ ...row, rank: i + 1 }))
    .filter((row) => row.login.toLowerCase().includes(query));
  const pages = Math.ceil(matches.length / pageSize);
  const current = Math.min(page, pages || 1);
  const start = (current - 1) * pageSize;

  return (
    <section className={panel} aria-labelledby="ranking-title">
      <div className="flex flex-wrap items-center justify-between gap-4 p-5">
        <h2 id="ranking-title" className="text-xl font-bold">
          Leaderboard
        </h2>
        <label className="flex w-full items-center gap-2 rounded-lg border border-[var(--border-color)] px-3 py-2 focus-within:ring-2 sm:w-72">
          <Search size={17} aria-hidden />
          <input
            type="search"
            aria-label="Search contributors"
            placeholder="Search GitHub usernames"
            className="min-w-0 flex-1 bg-transparent text-sm outline-none"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setPage(1);
            }}
          />
        </label>
      </div>
      <table className="w-full table-fixed text-left text-sm">
        <thead className="bg-[var(--bg-primary)] text-[var(--text-body)]">
          <tr>
            <th className="w-16 py-3 pl-3 sm:w-28 sm:pl-6">Rank</th>
            <th>Contributor</th>
            <th className="w-20 pr-3 text-right sm:w-32 sm:pr-6">Merged PRs</th>
          </tr>
        </thead>
        <tbody>
          {matches
            .slice(start, start + pageSize)
            .map(({ login, avatar_url, merged, rank }) => {
              const medal = medals[rank - 1];
              return (
                <tr
                  key={login}
                  className="border-t border-[var(--border-color)]"
                >
                  <td className="py-3 pl-3 sm:pl-6">
                    {medal ? (
                      <span
                        className={`inline-flex items-center gap-1 rounded-full px-2 py-1 font-bold ${medal[1]}`}
                      >
                        <Medal size={15} aria-hidden />
                        <span className="sr-only">{medal[0]} </span>
                        {rank}
                      </span>
                    ) : (
                      <span className="pl-3 tabular-nums">{rank}</span>
                    )}
                  </td>
                  <th scope="row" className="py-3 pr-1">
                    <a
                      className="flex items-center gap-2 font-semibold hover:underline"
                      href={`https://github.com/${login}`}
                    >
                      <Avatar key={avatar_url} login={login} url={avatar_url} />
                      <span className="break-all">{login}</span>
                    </a>
                  </th>
                  <td className="pr-3 text-right font-bold tabular-nums sm:pr-6">
                    {merged}
                  </td>
                </tr>
              );
            })}
        </tbody>
      </table>
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-color)] p-4">
        <p role="status" className="text-sm text-[var(--text-body)]">
          {matches.length
            ? `${start + 1}–${Math.min(start + pageSize, matches.length)} of ${matches.length}`
            : "No matching contributors"}
        </p>
        {pages > 1 && (
          <nav aria-label="Leaderboard pages" className="flex gap-2">
            <button
              className={button}
              disabled={current === 1}
              onClick={() => setPage(current - 1)}
            >
              Previous
            </button>
            <button
              className={button}
              disabled={current === pages}
              onClick={() => setPage(current + 1)}
            >
              Next
            </button>
          </nav>
        )}
      </div>
    </section>
  );
}

export default function Contributors() {
  const { data, isPending, isError, refetch, isFetching } = useQuery({
    queryKey: ["wocs-contributors"],
    queryFn: async ({ signal }) => {
      const response = await api.get("/contributors", {
        signal,
        timeout: 35000,
      });
      if (!Array.isArray(response.data?.contributors))
        throw new Error("Invalid leaderboard");
      return response.data;
    },
    retry: false,
    refetchInterval: 600000,
  });
  const rows = data?.contributors ?? [];
  return (
    <div className="mx-auto max-w-4xl space-y-6 px-4 py-8 text-[var(--text-main)] sm:py-12">
      <header>
        <p className="text-sm font-bold tracking-wider text-[var(--primary)]">
          WINTER OF CODE SOCIAL
        </p>
        <h1 className="mt-2 text-3xl font-bold tracking-tight sm:text-4xl">
          Contributors
        </h1>
        <p className="mt-2 text-[var(--text-body)]">
          Ranked by merged pull requests labelled WOCS in Smart Attendance. Ties
          are sorted by username.
        </p>
      </header>
      {isPending && (
        <div role="status" className={`${panel} space-y-4 p-6`}>
          <span>Loading contributors…</span>
          {[1, 2, 3].map((i) => (
            <div
              key={i}
              aria-hidden
              className="h-12 rounded-lg bg-[var(--bg-secondary)] motion-safe:animate-pulse"
            />
          ))}
        </div>
      )}
      {(isError || data?.stale) && (
        <div
          role="alert"
          className={`${panel} flex flex-wrap items-center justify-between gap-3 p-5`}
        >
          {data
            ? "Showing the last available rankings."
            : "Could not load contributors."}
          <button
            className={button}
            disabled={isFetching}
            onClick={() => refetch()}
          >
            Retry
          </button>
        </div>
      )}
      {data && (
        <>
          <div className="grid grid-cols-2 gap-3">
            {[
              [Users, "Contributors", rows.length],
              [
                GitMerge,
                "Merged PRs",
                rows.reduce((sum, row) => sum + row.merged, 0),
              ],
            ].map(([Icon, label, count]) => (
              <div
                key={label}
                className={`${panel} flex flex-wrap items-center gap-3 p-4 sm:p-6`}
              >
                <Icon aria-hidden className="text-[var(--primary)]" />
                <div>
                  <p className="text-sm text-[var(--text-body)]">{label}</p>
                  <p className="text-2xl font-bold">{count}</p>
                </div>
              </div>
            ))}
          </div>
          {rows.length ? (
            <Rankings rows={rows} />
          ) : (
            <p role="status" className={`${panel} p-6`}>
              No WOCS contributors yet.
            </p>
          )}
          <p className="text-sm text-[var(--text-body)]">
            Last updated{" "}
            <time dateTime={data.updated_at}>
              {new Date(data.updated_at).toLocaleString()}
            </time>
          </p>
        </>
      )}
    </div>
  );
}
