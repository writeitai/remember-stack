/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * The unmerge that reversed a merge (D166 §8.4).
 *
 * ``kept_supersessions`` counts the validity windows closed across the two
 * identities that the unmerge kept as decided.
 */
export type OutputIdentityMergeReversal = {
    kept_supersessions: number;
    reversal_id: string;
    reversed_at: string;
};

