/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OutputPendingProcessingQuote } from './OutputPendingProcessingQuote';
import type { OutputPipelineStageReadiness } from './OutputPipelineStageReadiness';
export type OutputVersionPipelineReadiness = {
    pending_processing_quote?: OutputPendingProcessingQuote | null;
    processing?: 'files_only' | 'sources' | 'full' | null;
    ready: boolean;
    stages: Array<OutputPipelineStageReadiness>;
    version_id: string;
};

