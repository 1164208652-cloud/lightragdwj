import { axiosInstance } from './lightrag'

export type OntologyClass = {
  iri: string
  label: string
  labels: Record<string, string>
  comment: string | null
  parents: string[]
  equivalent: string[]
  disjoint_with: string[]
  deprecated: boolean
}

export type OntologyProperty = {
  iri: string
  kind: 'object' | 'data' | 'annotation'
  label: string
  labels: Record<string, string>
  comment: string | null
  domain: string[]
  range: string[]
  sub_property_of: string[]
  inverse_of: string | null
  equivalent_property: string[]
  characteristics: string[]
  deprecated: boolean
}

export type OntologyConstraint = {
  class: string
  property: string | null
  kind: string
  value: string | number | null
  on_class: string | null
}

export type OntologyStats = {
  classes: number
  object_properties: number
  data_properties: number
  annotation_properties: number
  properties: number
  constraints: number
  triples: number
}

export type OntologySummary = {
  id: string
  name: string
  source_filename: string
  format: string
  created_at: string
  updated_at: string
  size_bytes: number
  stats: OntologyStats
  ontology_iris: string[]
}

export type OntologyDetail = OntologySummary & {
  imports: string[]
  classes: OntologyClass[]
  properties: OntologyProperty[]
  constraints: OntologyConstraint[]
}

export type OntologyValidationIssue = {
  severity: 'error' | 'warning'
  code: string
  subject: string
  message: string
}

export type OntologyValidation = {
  ok: boolean
  errors: number
  warnings: number
  issues: OntologyValidationIssue[]
}

export type SparqlResult = {
  type: string
  boolean?: boolean
  variables: string[]
  rows: Record<string, string | null>[]
}

export type OntologyFormat = { extension: string; name: string }

export const listOntologies = async (): Promise<{
  ontologies: OntologySummary[]
  supported_formats: OntologyFormat[]
}> => {
  const response = await axiosInstance.get('/ontology')
  return response.data
}

export const importOntology = async (file: File, name?: string): Promise<OntologyDetail> => {
  const formData = new FormData()
  formData.append('file', file)
  if (name && name.trim()) {
    formData.append('name', name.trim())
  }
  const response = await axiosInstance.post('/ontology/import', formData, {
    headers: { 'Content-Type': 'multipart/form-data' }
  })
  return response.data
}

export const getOntology = async (id: string): Promise<OntologyDetail> => {
  const response = await axiosInstance.get(`/ontology/${encodeURIComponent(id)}`)
  return response.data
}

export const deleteOntology = async (id: string): Promise<void> => {
  await axiosInstance.delete(`/ontology/${encodeURIComponent(id)}`)
}

export const validateOntology = async (id: string): Promise<OntologyValidation> => {
  const response = await axiosInstance.post(`/ontology/${encodeURIComponent(id)}/validate`)
  return response.data
}

export const queryOntology = async (
  id: string,
  query: string,
  limit: number = 200
): Promise<SparqlResult> => {
  const response = await axiosInstance.post(`/ontology/${encodeURIComponent(id)}/query`, {
    query,
    limit
  })
  return response.data
}

export const exportOntologyBlob = async (id: string, format: string = 'ttl'): Promise<Blob> => {
  const response = await axiosInstance.get(`/ontology/${encodeURIComponent(id)}/export`, {
    params: { format },
    responseType: 'blob'
  })
  return response.data
}
