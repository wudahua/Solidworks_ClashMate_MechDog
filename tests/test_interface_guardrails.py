"""Stage 4 interface convergence & engineering guardrail regression tests."""
import inspect
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FROZEN_PUBLIC_TOOLS = {
    'apply_mate', 'convert_motion_study', 'create_model_checkpoint', 'create_motion_study',
    'execute_mechanism_task', 'export_motion_curve', 'finish_mechanism_task', 'finish_motion_session',
    'get_environment', 'get_job', 'get_mechanism_task', 'get_motion_summary', 'get_recovery_state',
    'get_run_artifacts', 'import_assembly', 'inspect_model', 'list_drive_candidates',
    'list_mate_references', 'list_models', 'list_motion_studies', 'plan_mechanism_task',
    'preflight_motion', 'prepare_mechanism_task', 'preview_mate', 'read_run_poses',
    'replay_motion_frame', 'reset_study_time', 'restore_model_checkpoint', 'run_motion_study',
    'verify_motion_preservation',
}

FROZEN_PLAN_MECHANISM_TASK_PARAMS = {
    'task_id', 'candidate_id', 'moving_component_hint', 'reference_component_hint',
    'initial_state', 'alignment_mode', 'gear_ratio_numerator', 'gear_ratio_denominator',
    'input_shaft_hint', 'output_shaft_hint', 'input_gear_hint', 'output_gear_hint',
    'stationary_component_hints', 'assembly_intent', 'connection_intent', 'rigid_groups',
    'release_fixed_components', 'completion_scope', 'assembly_scope_hint', 'assembly_sequence',
    'auto_plan', 'group_seeds', 'verification_mode', 'output_component_hints',
    'initial_translation_limit_mm', 'validated_assembly_task_id', 'mate_changes',
    'target_openings_mm', 'aperture_output_hints', 'aperture_tip_end', 'coaxial_groups',
    'continue_verified_batch', 'material_assignments', 'independentize_mirrors',
    'component_setup', 'verify_jaw_cycle', 'reassembled_motion', 'drive_recipe_path',
}

FROZEN_SPECIAL_CANDIDATE_IDS = {
    'four-finger-101',
    'loop-hinge-probe',
    'loop-hinge-replace',
    'opposed-jaws',
}

FROZEN_ASSEMBLY_BRIEF_REVIEW_KEYS = {
    'angle_limit_review',
    'axial_location_review',
    'axial_support_review',
    'cross_layer_hinge_review',
    'flexible_review',
    'in_place_review',
    'loop_hinge_review',
    'mirror_sources_requiring_review',
    'mounting_review',
    'roller_guide_review',
}


class InterfaceGuardrailTests(unittest.TestCase):
    def test_public_mcp_tools_stay_exact_30(self):
        import motion_server
        registered = set(motion_server.mcp._tool_manager._tools.keys())
        self.assertEqual(len(registered), 30)
        self.assertEqual(registered, FROZEN_PUBLIC_TOOLS)

    def test_plan_mechanism_task_parameters_stay_converged(self):
        import motion_server
        actual = set(inspect.signature(motion_server.plan_mechanism_task).parameters.keys())
        unexpected = actual - FROZEN_PLAN_MECHANISM_TASK_PARAMS
        self.assertEqual(unexpected, set(), f'Unexpected new top-level plan_mechanism_task parameters: {sorted(unexpected)}')

    def test_no_new_single_sample_candidate_ids(self):
        found = set()
        pat = re.compile(r"""candidate_id\s*==\s*['"]([a-z0-9\-]+)['"]""")
        for p in list((ROOT / 'sw_mcp').glob('*.py')) + list((ROOT / 'sw_mcp' / 'conversation').glob('*.py')):
            found.update(pat.findall(p.read_text(encoding='utf-8')))
        unexpected = found - FROZEN_SPECIAL_CANDIDATE_IDS
        self.assertEqual(unexpected, set(), f'Unexpected special candidate_id branch: {sorted(unexpected)}')

    def test_no_new_parallel_review_keys_in_assembly_brief(self):
        text = (ROOT / 'sw_mcp' / 'conversation' / 'assembly_snapshot.py').read_text(encoding='utf-8')
        pat = re.compile(r"""assembly_brief'\]\['([a-z0-9_]+_review)'\]""")
        found = set(pat.findall(text))
        unexpected = found - FROZEN_ASSEMBLY_BRIEF_REVIEW_KEYS
        self.assertEqual(unexpected, set(), f'Unexpected new *_review blob on assembly_brief: {sorted(unexpected)}')

    def test_production_write_files_call_shared_evidence_guards(self):
        expected_calls = {
            'executor/ConnectionMateChanges.cs': ('ValidateMateChangeEntry(', 'VerifyLockRotationFeatureDelta('),
            'executor/AssemblyCompletion.cs': ('VerifyNewStudyMateMask(',),
            'executor/StudyReset.cs': ('VerifyStudyResetState(',),
            'executor/BasicMates.cs': ('ValidateBasicMatePairRules(',),
            'executor/ExternalGearPair.cs': ('ValidateExternalGearInputs(',),
            'executor/AssemblyConnections.cs': ('ValidateConnectionApplyAuthorization(',),
            'executor/MotionState.cs': ('RequireFrameAlignedClock(', 'OwnedAssemblyOpen.UsesLocalReferences('),
            'executor/ConnectionLayers.cs': ('FlexiblePinTrialMode(', 'FlexibleLinearTrialMode('),
        }
        for rel, symbols in expected_calls.items():
            txt = (ROOT / rel).read_text(encoding='utf-8')
            for sym in symbols:
                self.assertIn(sym, txt, f'{rel} must invoke shared guard {sym}')

    def test_minimal_change_planning_guidance_and_one_shot_clarification(self):
        from sw_mcp.conversation.assembly_snapshot import build_planning_guidance
        brief = {
            'write_scope_allowed': True,
            'proposed_goal_count': 4,
            'preserve_motion_trial': {'candidate': 'existing'},
            'flexible_review': {
                'branches': [
                    {'instance': 'sa/mc-1', 'trial_drive_scope': 'scoped_flexible_rotary_trial_candidate'},
                    {'instance': 'sa/ro-1', 'trial_drive_scope': 'read_only_review_required'},
                ],
            },
            'axial_location_review': {'minimal_repair': {'status': 'conditional_preview_available'}},
            'concentric_repair': {'plan_arguments': {'connection_intent': [{'kind': 'revolute'}, {'kind': 'revolute'}]}},
        }
        questions = [
            {'reason': 'unassigned_floating_part', 'instance': 'part_a'},
            {'reason': 'unassigned_floating_part', 'instance': 'part_a'},
            {'reason': 'unassigned_floating_part', 'instance': 'part_b'},
            {'technical_blocker': {'code': 'IN_PLACE_MATE'}},
            {'reason': 'ambiguous_joint_kind', 'pair': ['p1', 'p2']},
        ]
        guidance = build_planning_guidance(brief, questions)
        self.assertFalse(guidance['write_authorized'])
        self.assertEqual(guidance['ordering_policy'], 'minimal_change_first_read_only_before_write')
        route_names = [r['route'] for r in guidance['minimal_change_order']]
        # Zero-write routes come strictly before 1-mate repair, 2-mate repair, and whole_assembly
        self.assertEqual(
            route_names,
            ['preserve_motion_trial', 'scoped_flexible_rotary_trial', 'axial_minimal_repair',
             'concentric_pivot_repair', 'whole_assembly_completion'],
        )
        # Clarifications are deduplicated, technical blockers first, grouped for a single turn
        cl = guidance['clarifications']
        self.assertTrue(cl['single_turn_clarification_recommended'])
        self.assertEqual(cl['open_question_count'], 4)
        self.assertEqual([t['topic'] for t in cl['topics']], ['technical_blocker', 'ambiguous_joint_kind', 'unassigned_floating_part'])

    def test_readonly_guidance_reports_blockers_without_write_routes(self):
        from sw_mcp.conversation.assembly_snapshot import build_planning_guidance
        brief = {
            'write_scope_allowed': False,
            'write_scope_blockers': ['non_active_configuration_read_only', 'shared_document_read_only'],
            'proposed_goal_count': 0,
        }
        guidance = build_planning_guidance(brief, [])
        self.assertEqual([r['route'] for r in guidance['minimal_change_order']], ['read_only_review_required'])
        self.assertFalse(guidance['clarifications']['single_turn_clarification_recommended'])
        self.assertEqual(guidance['clarifications']['open_question_count'], 0)
