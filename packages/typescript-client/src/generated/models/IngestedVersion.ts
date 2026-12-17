/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type IngestedVersion = {
    byte_size?: number | null;
    content_hash: string;
    created: boolean;
    deployment_id: string;
    doc_id: string;
    mime?: string | null;
    opaque_lineage_id?: string | null;
    opaque_source_version_id?: string | null;
    parked?: 'no_route' | null;
    processing?: 'files_only' | 'sources' | 'full' | null;
    processing_admission?: 'not_required' | 'pending';
    registered_at?: string | null;
    storage_registration_id?: string | null;
    title?: string | null;
    version_id: string;
    version_key?: string | null;
    versioning_mode?: 'snapshot' | 'living' | null;
};

