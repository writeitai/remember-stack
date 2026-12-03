/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * The guard that fired on an automatic merge (D166 §8.2).
 *
 * ``kind`` is ``hub`` (independent documents mentioning each side) or
 * ``closure`` (members of each side). ``survivor_value`` and
 * ``absorbed_value`` are those counts, ``cap`` the guard's limit and ``bar``
 * the ``p_same`` a guarded pair needed to merge.
 */
export type OutputIdentityMergeGuard = {
    absorbed_value: number;
    bar: number | null;
    cap: number;
    kind: 'hub' | 'closure';
    survivor_value: number;
};

