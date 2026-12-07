/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * The state a pair decision left: the current roots of the two ids.
 *
 * One root after ``merge``, two after ``keep_apart``. ``merge_id`` is the
 * merge this call made; null when there was nothing to merge.
 */
export type OutputIdentityPairDecision = {
    decision: 'merge' | 'keep_apart';
    merge_id: string | null;
    roots: Array<string>;
};

