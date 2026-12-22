import { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { SigmaContainer, useRegisterEvents } from '@react-sigma/core'
import { EdgeArrowProgram } from 'sigma/rendering'
import type { Settings as SigmaSettings } from 'sigma/settings'
import '@react-sigma/core/lib/style.css'
import Button from '@/components/ui/Button'
import useIsDarkMode from '@/hooks/useIsDarkMode'
import type { OntologyDetail } from '@/api/ontology'
import { buildOntologyGraph, localName } from '@/lib/ontologyGraph'

function makeSettings(isDarkMode: boolean): Partial<SigmaSettings> {
  return {
    allowInvalidContainer: true,
    defaultEdgeType: 'arrow',
    edgeProgramClasses: { arrow: EdgeArrowProgram },
    renderEdgeLabels: true,
    labelSize: 12,
    edgeLabelSize: 9,
    labelRenderedSizeThreshold: 4,
    labelColor: { color: isDarkMode ? '#e5e7eb' : '#111827' },
    edgeLabelColor: { color: isDarkMode ? '#9ca3af' : '#4b5563' },
    defaultEdgeColor: isDarkMode ? '#64748b' : '#94a3b8'
  }
}

function GraphEvents({ onSelect }: { onSelect: (node: string | null) => void }) {
  const registerEvents = useRegisterEvents()

  useEffect(() => {
    registerEvents({
      clickNode: (event) => onSelect(event.node),
      clickStage: () => onSelect(null)
    })
    // registerEvents replaces the listener set on each call; the hook removes
    // the previous handlers itself, so no cleanup callback is needed here.
  }, [registerEvents, onSelect])

  return null
}

export default function OntologyGraph({ detail }: { detail: OntologyDetail }) {
  const { t } = useTranslation()
  const isDarkMode = useIsDarkMode()
  const [includeProperties, setIncludeProperties] = useState(false)
  const [selected, setSelected] = useState<string | null>(null)

  // A multi graph is required: a subclass edge and an object-property edge can
  // connect the same pair of classes. Passing it to SigmaContainer's `graph`
  // prop is what preserves multi-edges -- useLoadGraph() would import into
  // Sigma's default single-edge graph and throw.
  const graph = useMemo(
    () => buildOntologyGraph(detail, includeProperties),
    [detail, includeProperties]
  )
  const settings = useMemo(() => makeSettings(isDarkMode), [isDarkMode])

  const classByIri = useMemo(
    () => new Map(detail.classes.map((cls) => [cls.iri, cls])),
    [detail]
  )
  const propertyByIri = useMemo(
    () => new Map(detail.properties.map((prop) => [prop.iri, prop])),
    [detail]
  )
  const labelOf = (iri: string) =>
    classByIri.get(iri)?.label ?? propertyByIri.get(iri)?.label ?? localName(iri)

  // Derive the active selection during render so a toggle that removes the node
  // resolves without an effect that sets state.
  const activeSelection = selected && graph.hasNode(selected) ? selected : null
  const selectedClass = activeSelection ? classByIri.get(activeSelection) : undefined
  const selectedProperty = activeSelection
    ? propertyByIri.get(activeSelection)
    : undefined

  const children = selectedClass
    ? detail.classes.filter((cls) => cls.parents.includes(selectedClass.iri))
    : []
  const relatedProperties = selectedClass
    ? detail.properties.filter(
      (prop) =>
        prop.domain.includes(selectedClass.iri) ||
          prop.range.includes(selectedClass.iri)
    )
    : []
  const relatedConstraints = selectedClass
    ? detail.constraints.filter((constraint) => constraint.class === selectedClass.iri)
    : []

  return (
    <div className="h-[70vh] min-h-[440px] w-full overflow-hidden rounded border">
      <div className="flex h-full w-full">
        <div className="relative min-w-0 flex-1">
          <div className="absolute left-2 top-2 z-10">
            <Button
              size="sm"
              variant="outline"
              onClick={() => setIncludeProperties((value) => !value)}
            >
              {includeProperties
                ? t('ontology.graph.classEdges', '按类画关系')
                : t('ontology.graph.propertyNodes', '显示属性节点')}
            </Button>
          </div>
          {graph.order === 0 && (
            <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
              {t('ontology.graph.empty', 'Nothing to draw: no classes or properties')}
            </div>
          )}
          <SigmaContainer
            graph={graph}
            settings={settings}
            className="!bg-background !size-full overflow-hidden"
          >
            <GraphEvents onSelect={setSelected} />
          </SigmaContainer>
        </div>

        <aside className="w-72 shrink-0 overflow-auto border-l p-3 text-xs">
          {!activeSelection && (
            <div className="text-muted-foreground">
              {t('ontology.graph.clickHint', 'Click a node to see its details')}
            </div>
          )}
          {selectedClass && (
            <div className="space-y-2">
              <div className="text-sm font-semibold">{selectedClass.label}</div>
              <div className="break-all text-[11px] text-muted-foreground">
                {selectedClass.iri}
              </div>
              {selectedClass.comment && (
                <div className="whitespace-pre-wrap">{selectedClass.comment}</div>
              )}
              {selectedClass.parents.length > 0 && (
                <div>
                  <span className="text-muted-foreground">
                    {t('ontology.parents', 'Parents')}:
                  </span>{' '}
                  {selectedClass.parents.map(labelOf).join(', ')}
                </div>
              )}
              {children.length > 0 && (
                <div>
                  <span className="text-muted-foreground">
                    {t('ontology.children', 'Children')}:
                  </span>{' '}
                  {children.map((cls) => cls.label).join(', ')}
                </div>
              )}
              {relatedProperties.length > 0 && (
                <div>
                  <div className="text-muted-foreground">
                    {t('ontology.relatedProperties', 'Related properties')}
                  </div>
                  <ul className="mt-1 space-y-1">
                    {relatedProperties.map((prop) => (
                      <li key={prop.iri}>
                        <span className="font-medium">{prop.label}</span>{' '}
                        <span className="text-muted-foreground">({prop.kind})</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {relatedConstraints.length > 0 && (
                <div>
                  <div className="text-muted-foreground">
                    {t('ontology.constraints', 'Constraints')}
                  </div>
                  <ul className="mt-1 space-y-1">
                    {relatedConstraints.map((constraint, index) => (
                      <li key={index}>
                        {constraint.property ? labelOf(constraint.property) : ''}{' '}
                        <span className="font-mono">{constraint.kind}</span>{' '}
                        {constraint.on_class
                          ? labelOf(constraint.on_class)
                          : constraint.value !== null
                            ? labelOf(String(constraint.value))
                            : ''}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
          {selectedProperty && (
            <div className="space-y-2">
              <div className="text-sm font-semibold">{selectedProperty.label}</div>
              <div className="break-all text-[11px] text-muted-foreground">
                {selectedProperty.iri}
              </div>
              <div>
                <span className="text-muted-foreground">
                  {t('ontology.kind', 'Kind')}:
                </span>{' '}
                {selectedProperty.kind}
              </div>
              {selectedProperty.comment && (
                <div className="whitespace-pre-wrap">{selectedProperty.comment}</div>
              )}
              {selectedProperty.domain.length > 0 && (
                <div>
                  <span className="text-muted-foreground">
                    {t('ontology.domain', 'Domain')}:
                  </span>{' '}
                  {selectedProperty.domain.map(labelOf).join(', ')}
                </div>
              )}
              {selectedProperty.range.length > 0 && (
                <div>
                  <span className="text-muted-foreground">
                    {t('ontology.range', 'Range')}:
                  </span>{' '}
                  {selectedProperty.range.map(labelOf).join(', ')}
                </div>
              )}
              {selectedProperty.characteristics.length > 0 && (
                <div>
                  <span className="text-muted-foreground">
                    {t('ontology.characteristics', 'Characteristics')}:
                  </span>{' '}
                  {selectedProperty.characteristics.join(', ')}
                </div>
              )}
            </div>
          )}
        </aside>
      </div>
    </div>
  )
}
