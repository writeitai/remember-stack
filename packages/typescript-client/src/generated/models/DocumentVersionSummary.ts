/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { PendingProcessingQuote } from './PendingProcessingQuote';
export type DocumentVersionSummary = {
    error?: string | null;
    ingested_at: string;
    pending_processing_quote?: PendingProcessingQuote | null;
    processing?: 'files_only' | 'sources' | 'full' | null;
    status: 'ingesting' | 'converting' | 'structuring' | 'ready' | 'failed' | 'deleted';
    version_id: string;
    version_no: number;
};

