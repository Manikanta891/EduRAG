import { useEffect, useState, type FormEvent } from "react";
import { errorMessage, request } from "./api";

type Column = { name: string; type: string; pk: number; notnull: number; dflt_value: unknown };
type TableData = { columns: Column[]; rows: Record<string, unknown>[]; total: number; hidden_columns: string[]; foreign_keys: Record<string, unknown>[] };

export function Database({ revision, onChanged }: { revision: number; onChanged: () => void }) {
  const [tables, setTables] = useState<{ name: string; count: number }[]>([]);
  const [table, setTable] = useState("students");
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<TableData>();
  const [selected, setSelected] = useState<Record<string, unknown>>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    const abort = new AbortController();
    request<{ tables: typeof tables }>("/api/admin/database/tables", { signal: abort.signal })
      .then((result) => setTables(result.tables))
      .catch((cause) => { if (!abort.signal.aborted) setError(errorMessage(cause)); });
    return () => abort.abort();
  }, [revision]);
  useEffect(() => {
    const abort = new AbortController();
    setLoading(true); setError(""); setData(undefined); setSelected(undefined);
    request<TableData>(`/api/admin/database/tables/${encodeURIComponent(table)}?offset=${offset}&limit=25&q=${encodeURIComponent(search)}`, { signal: abort.signal })
      .then(setData).catch((cause) => { if (!abort.signal.aborted) setError(errorMessage(cause)); })
      .finally(() => { if (!abort.signal.aborted) setLoading(false); });
    return () => abort.abort();
  }, [table, offset, search, revision]);
  function submit(event: FormEvent) { event.preventDefault(); setOffset(0); setSearch(query.trim()); }
  return <section className="er-admin-stack">
    <div className="er-admin-page-head"><h2>Database inspector</h2><button onClick={onChanged} disabled={loading}>Refresh tables</button></div>
    <p className="er-admin-hint">Read-only inspection of every application table in the primary SQLite database. Passwords and session secrets are hidden. Search excludes hidden fields. Vector storage and embedding files are separate stores.</p>
    <div className="er-admin-panel">
      <div className="er-admin-fields">
        <label>Table<select value={table} onChange={(event) => { setTable(event.target.value); setOffset(0); setQuery(""); setSearch(""); }}>
          {tables.map((item) => <option key={item.name} value={item.name}>{item.name} ({item.count})</option>)}
        </select></label>
        <form onSubmit={submit}><label>Search table<input value={query} onChange={(event) => setQuery(event.target.value)} maxLength={120} /></label><button type="submit" disabled={loading}>Search</button></form>
      </div>
      {error && <p role="alert" className="er-admin-error">{error}</p>}
      {loading && <p role="status">Loading table…</p>}
      {data && <>
        <p role="status">{data.total} matching records · Rows {data.rows.length ? offset + 1 : 0}–{offset + data.rows.length}</p>
        {!!data.hidden_columns.length && <p className="er-admin-hint">Hidden fields: {data.hidden_columns.join(", ")}</p>}
        <details><summary>Columns and relationships</summary>
          <ul>{data.columns.map((column) => <li key={column.name}><strong>{column.name}</strong> · {column.type || "any type"}{column.pk ? " · primary key" : ""}{column.notnull ? " · required" : ""}</li>)}</ul>
          <h3>Foreign keys</h3><pre className="er-admin-inspect-json">{JSON.stringify(data.foreign_keys, null, 2)}</pre>
        </details>
        <div className="er-admin-table-scroll er-admin-inspect-table" role="region" aria-label={`${table} records`} tabIndex={0}>
          <table><thead><tr><th>Details</th>{data.columns.map((c) => <th key={c.name}>{c.name}</th>)}</tr></thead>
            <tbody>{data.rows.map((row, i) => <tr key={offset + i}><td><button onClick={() => setSelected(row)}>Inspect row {offset + i + 1}</button></td>{data.columns.map((c) => <td key={c.name}>{row[c.name] == null ? "NULL" : String(row[c.name]).slice(0, 160)}</td>)}</tr>)}</tbody>
          </table>
        </div>
        {!data.rows.length && <p>No matching records.</p>}
        <div className="er-admin-actions"><button disabled={loading || offset === 0} onClick={() => setOffset(Math.max(0, offset - 25))}>Previous rows</button><button disabled={loading || offset + 25 >= data.total} onClick={() => setOffset(offset + 25)}>Next rows</button></div>
        {selected && <section aria-label="Selected row details"><div className="er-admin-page-head"><h3>Full row details</h3><button onClick={() => setSelected(undefined)}>Close details</button></div><pre className="er-admin-inspect-json">{JSON.stringify(selected, null, 2)}</pre></section>}
      </>}
    </div>
  </section>;
}
