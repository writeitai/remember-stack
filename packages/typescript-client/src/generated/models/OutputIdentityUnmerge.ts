/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * What one unmerge left in place (D166 §8.4).
 *
 * ``already_reversed`` is true when the merge had been reversed before; the
 * reversal is then the existing one. ``snapshot_erased`` is true when a
 * forget had erased the merge's membership snapshot, so mentions decided
 * elsewhere after the merge stayed there.
 */
export type OutputIdentityUnmerge = {
    already_reversed: boolean;
    kept_supersessions: number;
    reversal_id: string;
    snapshot_erased: boolean;
};

