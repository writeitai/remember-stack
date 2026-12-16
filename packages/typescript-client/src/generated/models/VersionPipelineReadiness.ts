/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { PendingProcessingQuote } from './PendingProcessingQuote';
import type { PipelineStageReadiness } from './PipelineStageReadiness';
export type VersionPipelineReadiness = {
    pending_processing_quote?: PendingProcessingQuote | null;
    processing?: 'files_only' | 'sources' | 'full' | null;
    ready: boolean;
    stages: Array<PipelineStageReadiness>;
    version_id: string;
};

