/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type OutputFactEvidence = {
    claim_id: string;
    fact_id: string;
    fact_kind: 'relation' | 'observation';
    in_documents_filter?: boolean | null;
    stance: 'supports' | 'contradicts';
};

