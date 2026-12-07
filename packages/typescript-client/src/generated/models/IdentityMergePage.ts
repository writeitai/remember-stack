/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { IdentityMerge } from './IdentityMerge';
/**
 * One page of merges, newest first; pass ``next_cursor`` for the next.
 */
export type IdentityMergePage = {
    merges: Array<IdentityMerge>;
    next_cursor?: string | null;
};

