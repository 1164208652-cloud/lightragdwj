import Graph from 'graphology'
import random from 'graphology-layout/random'
import forceAtlas2 from 'graphology-layout-forceatlas2'
import type { OntologyDetail } from '@/api/ontology'

export function localName(iri: string): string {
  const hash = iri.lastIndexOf('#')
  const slash = iri.lastIndexOf('/')
  const cut = Math.max(hash, slash)
  return cut >= 0 ? iri.slice(cut + 1) || iri : iri
}

export function buildOntologyGraph(detail: OntologyDetail, includeProperties: boolean): Graph {
  const graph = new Graph({ multi: true, type: 'directed' })
  const classIris = new Set(detail.classes.map((cls) => cls.iri))

  for (const cls of detail.classes) {
    graph.addNode(cls.iri, {
      label: cls.label || localName(cls.iri),
      kind: 'class',
      size: 9,
      color: cls.deprecated ? '#9ca3af' : '#6366f1'
    })
  }

  // Subclass edges: child -> parent, so the arrow reads "is a".
  for (const cls of detail.classes) {
    for (const parent of cls.parents) {
      if (!classIris.has(parent)) continue
      const key = `sub|${cls.iri}|${parent}`
      if (graph.hasEdge(key)) continue
      graph.addEdgeWithKey(key, cls.iri, parent, {
        label: 'is-a',
        size: 1.2,
        color: '#94a3b8',
        kind: 'subclass'
      })
    }
  }

  if (includeProperties) {
    // Property-as-node view: domain class -> property -> range class. Data
    // property ranges are datatypes, not classes, so those arrows stop at the
    // property node.
    for (const prop of detail.properties) {
      if (prop.kind === 'annotation') continue
      graph.addNode(prop.iri, {
        label: prop.label || localName(prop.iri),
        kind: prop.kind === 'object' ? 'object-property' : 'data-property',
        size: 6,
        color: prop.kind === 'object' ? '#10b981' : '#f59e0b'
      })
      for (const domain of prop.domain) {
        if (!classIris.has(domain)) continue
        graph.addEdgeWithKey(`dom|${prop.iri}|${domain}`, domain, prop.iri, {
          size: 1,
          color: '#10b981',
          kind: 'domain'
        })
      }
      for (const range of prop.range) {
        if (!classIris.has(range)) continue
        graph.addEdgeWithKey(`rng|${prop.iri}|${range}`, prop.iri, range, {
          size: 1,
          color: '#f59e0b',
          kind: 'range'
        })
      }
    }
  } else {
    // Class-only view: object properties are edges between their domain and
    // range classes.
    for (const prop of detail.properties) {
      if (prop.kind !== 'object') continue
      const domains = prop.domain.filter((iri) => classIris.has(iri))
      const ranges = prop.range.filter((iri) => classIris.has(iri))
      for (const domain of domains) {
        for (const range of ranges) {
          const key = `prop|${prop.iri}|${domain}|${range}`
          if (graph.hasEdge(key)) continue
          graph.addEdgeWithKey(key, domain, range, {
            label: prop.label || localName(prop.iri),
            size: 1.5,
            color: '#0ea5e9',
            kind: 'property'
          })
        }
      }
    }
  }

  if (graph.order > 0) {
    // forceAtlas2 reads the current coordinates: this version does not seed
    // missing ones, so even a populated graph would come out as NaN (Sigma
    // then rejects the node). Seed every node first; a lone node also needs
    // coordinates even though there is nothing to lay out.
    random.assign(graph)
    if (graph.order > 1) {
      forceAtlas2.assign(graph, {
        iterations: graph.order > 200 ? 80 : 220,
        settings: { gravity: 1, adjustSizes: true }
      })
    }
  }
  return graph
}

