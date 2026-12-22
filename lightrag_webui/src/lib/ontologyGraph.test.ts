import { describe, expect, test } from 'bun:test'

import type { OntologyDetail } from '@/api/ontology'
import { buildOntologyGraph, localName } from './ontologyGraph'

const COMPANY = 'http://example.com/onto#Company'
const SUPPLIER = 'http://example.com/onto#Supplier'
const SUPPLIES = 'http://example.com/onto#supplies'

const detail: OntologyDetail = {
  id: 'demo',
  name: 'demo',
  source_filename: 'demo.ttl',
  format: 'turtle',
  created_at: '',
  updated_at: '',
  size_bytes: 0,
  stats: {
    classes: 2,
    object_properties: 1,
    data_properties: 0,
    annotation_properties: 0,
    properties: 1,
    constraints: 0,
    triples: 0
  },
  ontology_iris: [],
  imports: [],
  classes: [
    {
      iri: COMPANY,
      label: 'Company',
      labels: {},
      comment: null,
      parents: [],
      equivalent: [],
      disjoint_with: [],
      deprecated: false
    },
    {
      iri: SUPPLIER,
      label: 'Supplier',
      labels: {},
      comment: null,
      parents: [COMPANY],
      equivalent: [],
      disjoint_with: [],
      deprecated: false
    }
  ],
  properties: [
    {
      iri: SUPPLIES,
      kind: 'object',
      label: 'supplies',
      labels: {},
      comment: null,
      domain: [SUPPLIER],
      range: [COMPANY],
      sub_property_of: [],
      inverse_of: null,
      equivalent_property: [],
      characteristics: [],
      deprecated: false
    }
  ],
  constraints: []
}

describe('buildOntologyGraph', () => {
  test('keeps the subclass edge and the object-property edge between the same pair', () => {
    const graph = buildOntologyGraph(detail, false)

    expect(graph.multi).toBe(true)
    expect(graph.order).toBe(2)
    expect(graph.size).toBe(2)
    expect(graph.edges(SUPPLIER, COMPANY).sort()).toEqual(
      [`sub|${SUPPLIER}|${COMPANY}`, `prop|${SUPPLIES}|${SUPPLIER}|${COMPANY}`].sort()
    )

    // forceAtlas2 does not seed missing coordinates; every node must end up
    // with finite x/y or Sigma refuses to render it.
    for (const node of graph.nodes()) {
      const { x, y } = graph.getNodeAttributes(node)
      expect(Number.isFinite(x)).toBe(true)
      expect(Number.isFinite(y)).toBe(true)
    }
  })

  test('property-node mode wires domain -> property -> range', () => {
    const graph = buildOntologyGraph(detail, true)

    expect(graph.hasNode(SUPPLIES)).toBe(true)
    expect(graph.order).toBe(3)
    expect(graph.edges(SUPPLIER, SUPPLIES)).toEqual([`dom|${SUPPLIES}|${SUPPLIER}`])
    expect(graph.edges(SUPPLIES, COMPANY)).toEqual([`rng|${SUPPLIES}|${COMPANY}`])
    // Only the subclass edge remains between the classes; the object property
    // is a node in this mode, not a direct edge.
    expect(graph.edges(SUPPLIER, COMPANY)).toEqual([`sub|${SUPPLIER}|${COMPANY}`])
  })

  test('localName falls back to the IRI fragment', () => {
    expect(localName(COMPANY)).toBe('Company')
    expect(localName('urn:thing')).toBe('urn:thing')
  })
})
