/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type OutputPipelineStageReadiness = {
    /**
     * Dead-lettered prerequisite preventing this missing stage from running.
     */
    blocked_by?: string | null;
    component_version: string;
    defer_reason: 'scheduled' | 'retry_backoff' | 'budget' | 'no_route' | 'admission' | null;
    finished_at: string | null;
    stage: string;
    status: 'missing' | 'pending' | 'running' | 'succeeded' | 'failed' | 'dead_letter' | 'skipped';
};

