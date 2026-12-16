/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OutputPendingProcessingQuote } from './OutputPendingProcessingQuote';
export type OutputDocumentVersionSummary = {
    error: string | null;
    ingested_at: string;
    pending_processing_quote?: OutputPendingProcessingQuote | null;
    processing?: 'files_only' | 'sources' | 'full' | null;
    status: 'ingesting' | 'converting' | 'structuring' | 'ready' | 'failed' | 'deleted';
    version_id: string;
    version_no: number;
};

