/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { IdentityMergeGuard } from './IdentityMergeGuard';
import type { IdentityMergeReversal } from './IdentityMergeReversal';
/**
 * One merge of two entities: ids, names, who decided it, and its reversal.
 *
 * ``decided_by`` is ``auto`` for the identity job and ``human`` for an
 * explicit decision. ``p_same`` and ``guard`` describe an automatic merge
 * and are null for an explicit one. ``reversal`` is set once the merge was
 * unmerged.
 */
export type IdentityMerge = {
    absorbed_id: string;
    absorbed_name: string;
    decided_at: string;
    decided_by: 'auto' | 'human';
    guard?: IdentityMergeGuard | null;
    merge_id: string;
    p_same?: number | null;
    reversal?: IdentityMergeReversal | null;
    survivor_id: string;
    survivor_name: string;
};
