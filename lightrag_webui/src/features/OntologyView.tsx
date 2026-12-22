import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import Button from '@/components/ui/Button'
import Input from '@/components/ui/Input'
import Textarea from '@/components/ui/Textarea'
import OntologyGraph from '@/features/OntologyGraph'
import {
  deleteOntology,
  exportOntologyBlob,
  getOntology,
  importOntology,
  listOntologies,
  queryOntology,
  validateOntology,
  type OntologyDetail,
  type OntologyFormat,
  type OntologySummary,
  type OntologyValidation,
  type SparqlResult
} from '@/api/ontology'

type Section = 'graph' | 'classes' | 'properties' | 'constraints' | 'validation' | 'sparql'

const DEFAULT_SPARQL = 'SELECT ?s ?p ?o WHERE { ?s ?p ?o } LIMIT 20'

function errorMessage(error: unknown): string {
  if (typeof error === 'object' && error !== null) {
    const candidate = error as {
      response?: { data?: { detail?: string } }
      message?: string
    }
    if (candidate.response?.data?.detail) {
      return candidate.response.data.detail
    }
    if (candidate.message) {
      return candidate.message
    }
  }
  return 'Unknown error'
}

export default function OntologyView() {
  const { t } = useTranslation()
  const [ontologies, setOntologies] = useState<OntologySummary[]>([])
  const [formats, setFormats] = useState<OntologyFormat[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detail, setDetail] = useState<OntologyDetail | null>(null)
  const [section, setSection] = useState<Section>('graph')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const [file, setFile] = useState<File | null>(null)
  const [name, setName] = useState('')
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const [report, setReport] = useState<OntologyValidation | null>(null)
  const [sparql, setSparql] = useState(DEFAULT_SPARQL)
  const [sparqlResult, setSparqlResult] = useState<SparqlResult | null>(null)

  const refresh = useCallback(async () => {
    try {
      const data = await listOntologies()
      setOntologies(data.ontologies)
      setFormats(data.supported_formats)
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [])

  useEffect(() => {
    // refresh() awaits the request before touching state; the lint rule cannot
    // see through the callback, so it gets the same explicit opt-out the other
    // panels use.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refresh()
  }, [refresh])

  const openOntology = useCallback(async (id: string) => {
    setError(null)
    setReport(null)
    setSparqlResult(null)
    try {
      const data = await getOntology(id)
      setSelectedId(id)
      setDetail(data)
      setSection('graph')
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [])

  const handleImport = useCallback(async () => {
    if (!file) return
    setBusy(true)
    setError(null)
    try {
      const created = await importOntology(file, name)
      setFile(null)
      setName('')
      await refresh()
      setSelectedId(created.id)
      setDetail(created)
      setReport(null)
      setSparqlResult(null)
      setSection('graph')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }, [file, name, refresh])

  const handleValidate = useCallback(async () => {
    if (!detail) return
    try {
      setReport(await validateOntology(detail.id))
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [detail])

  const handleQuery = useCallback(async () => {
    if (!detail || !sparql.trim()) return
    try {
      setSparqlResult(await queryOntology(detail.id, sparql))
      setError(null)
    } catch (err) {
      setError(errorMessage(err))
      setSparqlResult(null)
    }
  }, [detail, sparql])

  const handleExport = useCallback(async () => {
    if (!detail) return
    try {
      const blob = await exportOntologyBlob(detail.id, 'ttl')
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${detail.id}.ttl`
      link.click()
      URL.revokeObjectURL(url)
      setError(null)
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [detail])

  const handleDelete = useCallback(async () => {
    if (!detail) return
    if (!window.confirm(t('ontology.confirmDelete', 'Delete this ontology?'))) return
    try {
      await deleteOntology(detail.id)
      setSelectedId(null)
      setDetail(null)
      setReport(null)
      setSparqlResult(null)
      await refresh()
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [detail, refresh, t])

  // Flatten the class hierarchy for display. A class whose parents are all
  // missing from this ontology is treated as a root; cycles are broken by the
  // visited set rather than recursing forever.
  const classRows = useMemo(() => {
    if (!detail) return []
    const byIri = new Map(detail.classes.map((cls) => [cls.iri, cls]))
    const children = new Map<string, string[]>()
    const roots: string[] = []
    for (const cls of detail.classes) {
      const parents = cls.parents.filter((parent) => byIri.has(parent))
      if (parents.length === 0) {
        roots.push(cls.iri)
      }
      for (const parent of parents) {
        const list = children.get(parent) ?? []
        list.push(cls.iri)
        children.set(parent, list)
      }
    }
    const rows: { cls: OntologyDetail['classes'][number]; depth: number }[] = []
    const visited = new Set<string>()
    const walk = (iri: string, depth: number) => {
      if (visited.has(iri)) return
      const cls = byIri.get(iri)
      if (!cls) return
      visited.add(iri)
      rows.push({ cls, depth })
      for (const child of children.get(iri) ?? []) {
        walk(child, depth + 1)
      }
    }
    for (const root of roots.sort()) {
      walk(root, 0)
    }
    for (const cls of detail.classes) {
      if (!visited.has(cls.iri)) {
        walk(cls.iri, 0)
      }
    }
    return rows
  }, [detail])

  const labelByIri = useMemo(() => {
    const labels = new Map<string, string>()
    if (!detail) return labels
    for (const cls of detail.classes) labels.set(cls.iri, cls.label)
    for (const prop of detail.properties) labels.set(prop.iri, prop.label)
    return labels
  }, [detail])

  const labelOf = (iri: string) => labelByIri.get(iri) ?? iri.split('#').pop() ?? iri

  const sectionButton = (value: Section, label: string) => (
    <button
      key={value}
      type="button"
      className={`rounded px-2 py-1 text-sm ${
        section === value ? 'bg-primary text-primary-foreground' : 'bg-muted text-muted-foreground'
      }`}
      onClick={() => setSection(value)}
    >
      {label}
    </button>
  )

  return (
    <div className="flex h-full w-full overflow-hidden">
      <aside className="w-80 shrink-0 space-y-3 overflow-auto border-r p-3">
        <div className="text-base font-semibold">
          {t('ontology.title', 'Ontology')}
        </div>
        <p className="text-xs text-muted-foreground">
          {t(
            'ontology.subtitle',
            'Independent TBox models. Not used by retrieval or the knowledge graph.'
          )}
        </p>

        <div className="space-y-2 rounded border p-2">
          <input
            ref={fileInputRef}
            type="file"
            className="hidden"
            accept=".ttl,.turtle,.owl,.rdf,.xml,.jsonld,.json,.nt"
            onChange={(event) => setFile(event.target.files?.[0] ?? null)}
          />
          <div
            className="flex items-center gap-2 rounded border border-dashed p-2"
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault()
              const dropped = event.dataTransfer.files?.[0]
              if (dropped) setFile(dropped)
            }}
          >
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => fileInputRef.current?.click()}
            >
              {t('ontology.chooseFile', 'Choose file')}
            </Button>
            <span className="min-w-0 flex-1 truncate text-[11px] text-muted-foreground">
              {file ? file.name : t('ontology.noFile', 'No file selected')}
            </span>
          </div>
          <Input
            placeholder={t('ontology.namePlaceholder', 'Name (optional)')}
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
          <Button
            size="sm"
            disabled={busy}
            onClick={() => {
              if (!file) {
                fileInputRef.current?.click()
                return
              }
              void handleImport()
            }}
          >
            {busy ? t('ontology.importing', 'Importing...') : t('ontology.import', 'Import')}
          </Button>
          <div className="text-[11px] text-muted-foreground">
            {formats.map((item) => item.extension).join(' ')}
          </div>
        </div>

        <div className="space-y-1">
          {ontologies.length === 0 && (
            <div className="text-xs text-muted-foreground">
              {t('ontology.empty', 'No ontology yet. Import an OWL/Turtle/JSON-LD file.')}
            </div>
          )}
          {ontologies.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => void openOntology(item.id)}
              className={`block w-full rounded border px-2 py-1.5 text-left text-sm ${
                item.id === selectedId ? 'border-primary bg-muted' : 'border-transparent hover:bg-muted'
              }`}
            >
              <div className="truncate font-medium">{item.name}</div>
              <div className="truncate text-[11px] text-muted-foreground">
                {item.id} · {item.stats.classes} classes
              </div>
            </button>
          ))}
        </div>
      </aside>

      <main className="min-w-0 flex-1 overflow-auto p-4">
        {error && (
          <div className="mb-3 rounded border border-destructive/50 bg-destructive/10 p-2 text-sm text-destructive">
            {error}
          </div>
        )}

        {!detail && (
          <div className="text-sm text-muted-foreground">
            {t('ontology.selectHint', 'Select an ontology, or import one.')}
          </div>
        )}

        {detail && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-3">
              <h2 className="text-lg font-semibold">{detail.name}</h2>
              <span className="text-xs text-muted-foreground">{detail.id}</span>
              <span className="text-xs text-muted-foreground">· {detail.format}</span>
              <div className="ml-auto flex gap-2">
                <Button size="sm" variant="outline" onClick={() => void handleValidate()}>
                  {t('ontology.validate', 'Validate')}
                </Button>
                <Button size="sm" variant="outline" onClick={() => void handleExport()}>
                  {t('ontology.export', 'Export TTL')}
                </Button>
                <Button size="sm" variant="destructive" onClick={() => void handleDelete()}>
                  {t('ontology.delete', 'Delete')}
                </Button>
              </div>
            </div>

            <div className="text-xs text-muted-foreground">
              {detail.stats.classes} classes · {detail.stats.properties} properties (
              {detail.stats.object_properties} object / {detail.stats.data_properties} data) ·{' '}
              {detail.stats.constraints} constraints · {detail.stats.triples} triples
            </div>

            <div className="flex flex-wrap gap-1">
              {sectionButton('graph', t('ontology.graphTab', 'Graph'))}
              {sectionButton('classes', `${t('ontology.classes', 'Classes')} (${detail.classes.length})`)}
              {sectionButton(
                'properties',
                `${t('ontology.properties', 'Properties')} (${detail.properties.length})`
              )}
              {sectionButton(
                'constraints',
                `${t('ontology.constraints', 'Constraints')} (${detail.constraints.length})`
              )}
              {sectionButton('validation', t('ontology.validation', 'Validation'))}
              {sectionButton('sparql', 'SPARQL')}
            </div>

            {section === 'graph' && <OntologyGraph detail={detail} />}

            {section === 'classes' && (
              <div className="rounded border">
                {classRows.map(({ cls, depth }) => (
                  <div
                    key={cls.iri}
                    className={`flex items-baseline gap-2 px-2 py-1 text-sm ${
                      depth > 0 ? 'text-foreground' : 'font-medium'
                    }`}
                    style={{ paddingLeft: `${8 + depth * 16}px` }}
                    title={cls.comment ?? cls.iri}
                  >
                    <span>{cls.label}</span>
                    <span className="truncate text-[11px] text-muted-foreground">{cls.iri}</span>
                  </div>
                ))}
              </div>
            )}

            {section === 'properties' && (
              <div className="overflow-auto rounded border">
                <table className="w-full text-left text-sm">
                  <thead className="bg-muted text-xs text-muted-foreground">
                    <tr>
                      <th className="p-2">{t('ontology.label', 'Label')}</th>
                      <th className="p-2">{t('ontology.kind', 'Kind')}</th>
                      <th className="p-2">{t('ontology.domain', 'Domain')}</th>
                      <th className="p-2">{t('ontology.range', 'Range')}</th>
                      <th className="p-2">{t('ontology.characteristics', 'Characteristics')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.properties.map((prop) => (
                      <tr key={prop.iri} className="border-t" title={prop.iri}>
                        <td className="p-2">{prop.label}</td>
                        <td className="p-2">{prop.kind}</td>
                        <td className="p-2">{prop.domain.map(labelOf).join(', ')}</td>
                        <td className="p-2">{prop.range.map(labelOf).join(', ')}</td>
                        <td className="p-2">{prop.characteristics.join(', ')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {section === 'constraints' && (
              <div className="overflow-auto rounded border">
                <table className="w-full text-left text-sm">
                  <thead className="bg-muted text-xs text-muted-foreground">
                    <tr>
                      <th className="p-2">{t('ontology.class', 'Class')}</th>
                      <th className="p-2">{t('ontology.property', 'Property')}</th>
                      <th className="p-2">{t('ontology.kind', 'Kind')}</th>
                      <th className="p-2">{t('ontology.value', 'Value')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.constraints.map((constraint, index) => (
                      <tr key={index} className="border-t">
                        <td className="p-2">{labelOf(constraint.class)}</td>
                        <td className="p-2">
                          {constraint.property ? labelOf(constraint.property) : ''}
                        </td>
                        <td className="p-2">{constraint.kind}</td>
                        <td className="p-2">
                          {constraint.on_class
                            ? labelOf(constraint.on_class)
                            : constraint.value !== null
                              ? labelOf(String(constraint.value))
                              : ''}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {section === 'validation' && (
              <div className="space-y-2">
                {!report && (
                  <div className="text-sm text-muted-foreground">
                    {t('ontology.validateHint', 'Run Validate to check the TBox.')}
                  </div>
                )}
                {report && (
                  <>
                    <div className="text-sm">
                      {report.ok
                        ? t('ontology.validationOk', 'No errors found')
                        : t('ontology.validationFail', 'Validation found errors')}{' '}
                      · {report.errors} errors · {report.warnings} warnings
                    </div>
                    <div className="rounded border">
                      {report.issues.length === 0 && (
                        <div className="p-2 text-sm text-muted-foreground">
                          {t('ontology.noIssues', 'No issues')}
                        </div>
                      )}
                      {report.issues.map((issue, index) => (
                        <div key={index} className="border-t p-2 text-sm">
                          <span className="mr-2 text-xs uppercase text-muted-foreground">
                            {issue.severity}
                          </span>
                          <span className="mr-2 font-mono text-xs">{issue.code}</span>
                          {issue.message}
                        </div>
                      ))}
                    </div>
                  </>
                )}
              </div>
            )}

            {section === 'sparql' && (
              <div className="space-y-2">
                <Textarea
                  rows={6}
                  className="font-mono text-xs"
                  value={sparql}
                  onChange={(event) => setSparql(event.target.value)}
                />
                <Button size="sm" onClick={() => void handleQuery()}>
                  {t('ontology.run', 'Run')}
                </Button>
                {sparqlResult && (
                  <div className="text-sm">
                    {sparqlResult.type === 'ASK' ? (
                      <div>
                        {t('ontology.askResult', 'Boolean')}: {String(sparqlResult.boolean)}
                      </div>
                    ) : (
                      <div className="overflow-auto rounded border">
                        <table className="w-full text-left text-xs">
                          <thead className="bg-muted">
                            <tr>
                              {sparqlResult.variables.map((variable) => (
                                <th key={variable} className="p-2">
                                  {variable}
                                </th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {sparqlResult.rows.map((row, index) => (
                              <tr key={index} className="border-t">
                                {sparqlResult.variables.map((variable) => (
                                  <td key={variable} className="p-2 font-mono">
                                    {row[variable] ?? ''}
                                  </td>
                                ))}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </main>
    </div>
  )
}
