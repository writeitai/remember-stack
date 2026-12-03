/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OutputIdentityMerge } from './OutputIdentityMerge';
/**
 * One page of merges, newest first; pass ``next_cursor`` for the next.
 */
export type OutputIdentityMergePage = {
    merges: Array<OutputIdentityMerge>;
    next_cursor: string | null;
};

