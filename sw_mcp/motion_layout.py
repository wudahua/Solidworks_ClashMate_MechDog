"""Task-independent drive hints from existing constraints. Never plans a CAD edit."""
from collections import defaultdict, deque
from . import assembly_connections as joints


def _matching_pivot(mate, line):
    try:
        return mate.get('type') == 1 and all(
            (e.get('geometry') or {}).get('kind') == 'cylindrical_axis'
            and joints._line_matches(e['geometry'],line) for e in mate['entities'])
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError):
        return False


def repeated_paths(edges, support, distance):
    """Match unbranched paths from a shared moving fork back to the support.

    Only use a resolved input and a tree after the support has been removed.
    Keep parallel references in the signature, without inferring symmetry.
    """
    if not distance or len(support)!=1:
        return []
    root, = support
    joints = defaultdict(list)
    neighbors = defaultdict(set)
    for e in edges:
        a,b=e['group_a'],e['group_b']
        neighbors[a].add(b)
        neighbors[b].add(a)
        joints[frozenset((a,b))].append(e['kind'])
    if sum(len(neighbors[x]-support) for x in distance)!=2*(len(distance)-1):
        return []
    result=[]
    for fork in sorted(distance):
        children=sorted(x for x in neighbors[fork]-support if distance[x]>distance[fork])
        if len(children)<2:
            continue
        paths=defaultdict(list)
        for child in children:
            chain=[fork,child]
            while True:
                current=chain[-1]
                onward=neighbors[current]-{chain[-2]}
                if len(onward)!=1:
                    break
                nxt,=onward
                chain.append(nxt)
                if nxt==root:
                    signature=tuple(tuple(sorted(joints[frozenset(pair)])) for pair in zip(chain,chain[1:]))
                    paths[signature].append(chain)
                    break
        for signature,chains in sorted(paths.items()):
            if len(chains)<2:
                continue
            for chain in chains:
                result.append(dict(family_start=fork,group_path=chain,parallel_joint_kinds=[list(row) for row in signature],
                                   sibling_count=len(chains),geometry_symmetry_proven=False,motion_verified=False,
                                   scope='repeated_supported_joint_topology_only'))
    return result


def build(survey, overview, graph):
    """Collapse internally rigid bodies, keeping the actual joint owners.

    A rank-five *relative* projection alone can be an instantaneous centre
    of an arbitrary coupler. Require a direct rank-five joint at the support
    and a matching physical concentric mate for a rotary drive.
    """
    by = graph.by_id
    order = lambda cid: (by[cid]['instance'], cid)
    flags = set()
    structure = survey.get('structural_relations') or {}
    if (graph.unknown or graph.inactive or survey.get('skipped') or survey.get('nonlinear_constraints')
            or structure.get('issues') or structure.get('patterns') or structure.get('mirrors')
            or structure.get('feature_inventory_truncated') or graph.patterns):
        flags.add('review_native_relations')
    if (not graph.hierarchy['supported_for_connection_writes'] or any(graph.hierarchy['parents'].values())
            or any(c.get('subassembly') for c in by.values())):
        flags.add('review_hierarchy')
    if len({c['instance'].casefold() for c in by.values()}) != len(by):
        flags.add('ambiguous_instances')
    freedom = 6 * len(by) - len(graph.matrix.pivots)
    if freedom != 1:
        flags.add('multiple_or_no_supported_coordinates')
    bodies = [sorted(row['members'], key=order) for row in overview['observed_rigid_groups']]
    assigned = {cid for body in bodies for cid in body}
    bodies.extend([cid] for cid in by if cid not in assigned)
    bodies.sort(key=lambda body: order(body[0]))
    group = {cid:i for i, body in enumerate(bodies) for cid in body}
    support = set()
    roles = []
    bases = []
    fixed_only = not graph.direct and not graph.ground_links
    if fixed_only and any(c.get('fixed_component') is True for c in by.values()):
        flags.add('fixed_flags_without_supported_connections')
    rooted = {link['component_id'] for link in graph.ground_links}
    for i, body in enumerate(bodies):
        ranks = {graph.rank(cid) for cid in body}
        fixed = any(by[cid].get('fixed_component') is True for cid in body)
        basis = 'insufficient_evidence'
        if ranks == {6} and fixed and not fixed_only and any(graph.adj[cid] for cid in body):
            support.add(i)
            role = 'support'
            basis = 'fixed_with_observed_connections'
        elif ranks == {6} and not fixed and rooted.intersection(body):
            role = 'support_candidate'
            basis = 'verified_root_mates_and_full_supported_ground_rank'
            flags.add('review_root_grounding')
        elif fixed:
            role = 'review_required'
            basis = 'fixed_flag_only'
            flags.add('unresolved_body')
        elif ranks == {5} and not fixed:
            role = 'moving_candidate'
            basis = 'one_supported_instantaneous_coordinate'
            if any((by[cid].get('constraint_state') or {}).get('fully_constrained') is True for cid in body):
                flags.add('native_constraint_conflict')
        else:
            role = 'review_required'
            flags.add('unresolved_body')
        roles.append(role)
        bases.append(basis)
    if len(support) != 1:
        flags.add('single_support_required')
    mates = defaultdict(list)
    for m in survey['mates']:
        entities = m.get('entities') or []
        if len(entities) == 2 and m.get('suppressed') is False:
            mates[frozenset(e.get('component_id') for e in entities)].append(m)
    edges = []
    adj = defaultdict(set)
    drives = defaultdict(list)
    for joint in overview['observed_joint_recommendations']:
        a, b = joint['component_a'], joint['component_b']
        x, y = group[a], group[b]
        if x == y:
            continue
        if x in support or (y not in support and x > y):
            a, b, x, y = b, a, y, x
        direct = joint['supported_direct_rank']
        kind = joint['suggested_kind']
        ids = mates[frozenset((a,b))]
        axis = joint.get('axis_global')
        point = joint.get('axis_point_global_m')
        evidence = dict(group_a=x, group_b=y, instance_a=by[a]['instance'], instance_b=by[b]['instance'],
                        kind=kind, direct_rank=direct, effective_rank=joint['supported_effective_rank'],
                        axis_global=axis, axis_point_global_m=point,
                        mate_ids=[m.get('native_feature_id') for m in ids][:16], mate_count=len(ids))
        edges.append(evidence)
        if direct != 5 or kind not in ('revolute','prismatic') or joint['supported_effective_rank'] != 5:
            flags.add('review_indirect_joint')
            continue
        adj[x].add(y)
        adj[y].add(x)
        if y not in support:
            continue
        line = dict(axis_global=axis, reference_point_global_m=point)
        if kind == 'revolute' and not any(_matching_pivot(m,line) for m in ids):
            flags.add('review_pivot_material')
            continue
        drives[x].append(evidence)
    # Every observed inter-body relationship must be accounted for.
    if len(edges) != sum(group[a] != group[b] for a,b in graph.direct):
        flags.add('unclassified_links')
    if not drives:
        flags.add('no_direct_supported_input')
    preferred = None
    priority = None
    if not flags:
        for options in drives.values():
            options.sort(key=lambda e:(e['instance_a'],e['instance_b']))
        # Multiple members of the same body pivoting about one common line
        # provide a shared input hypothesis. Never break a tie by file order.
        common = [x for x, options in drives.items() if len({e['instance_a'] for e in options}) > 1
                  and all(e['kind']=='revolute' and joints._line_matches(
                      dict(axis_global=e['axis_global'],reference_point_global_m=e['axis_point_global_m']),
                      dict(axis_global=options[0]['axis_global'],reference_point_global_m=options[0]['axis_point_global_m']))
                      for e in options)]
        if len(drives)==1:
            preferred, priority = next(iter(drives)), 'only_grounded_input_group'
        elif len(common)==1:
            preferred, priority = common[0], 'shared_coaxial_pivots_in_one_moving_group'
        else:
            flags.add('choose_input_group')
    distance = {}
    if preferred is not None:
        distance[preferred] = 0
        queue = deque([preferred])
        while queue:
            x = queue.popleft()
            for y in adj[x] - support - distance.keys():
                distance[y] = distance[x]+1
                queue.append(y)
        if len(distance)+len(support)!=len(bodies):
            flags.add('no_moving_path_to_all_groups')
            preferred = None
            distance.clear()
    branches = repeated_paths(edges,support,distance) if not flags else []
    rows = [dict(instance=by[cid]['instance'], group_id=i, role=roles[i],role_basis=bases[i],
                 supported_ground_rank=graph.rank(cid),design_intent_proven=False,
                 grounded_joint_candidate=i in drives, moving_path_steps=distance.get(i),
                 native_fixed=by[cid].get('fixed_component'), motion_verified=False)
            for i, body in enumerate(bodies) for cid in body]
    info = dict(scope='current_supported_instantaneous_constraints', component_count=len(by),
                body_count=len(bodies), support_count=len(support), joint_count=len(edges),
                root_support_candidate_count=roles.count('support_candidate'),
                fixed_only_member_count=sum(len(b) for b,basis in zip(bodies,bases) if basis=='fixed_flag_only'),
                repeated_branch_count=len(branches),
                input_group_count=len(drives), supported_free_coordinates=freedom,
                review_reasons=sorted(flags), design_intent_proven=False, global_DOF_certified=False,
                motion_verified=False, write_dispatched=False)
    if preferred is not None:
        e = drives[preferred][0]
        info['preferred_input'] = dict(group_id=preferred, basis=priority,
            motion='rotary' if e['kind']=='revolute' else 'linear',
            moving_component_hint=e['instance_a'],reference_component_hint=e['instance_b'],
            axis_global=e['axis_global'],axis_point_global_m=e['axis_point_global_m'])
    return dict(summary=info, members=rows, branches=branches, links=sorted(edges,key=lambda e:(e['instance_a'],e['instance_b'])))


def route(overview, assessment, review):
    """Offer a separate motion trial, never an automatic supplement or token."""
    layout = overview.get('motion_layout')
    if not layout:
        return None
    summary = layout['summary']
    issues = assessment.get('proposal_review_issues',[])
    if (not summary.get('preferred_input') or summary['review_reasons'] or not review.get('complete')
            or review.get('mate_health_issues') or review.get('in_place_review')
            or review.get('write_scope_allowed') is False or not assessment.get('accounting_complete')
            or not (assessment.get('candidate_search') or {}).get('all_pair_ranges_read')
            or assessment.get('mechanical_question_groups') or assessment.get('unresolved_connection_candidates')
            or assessment.get('scoped_recommendations') or assessment.get('expected_added_mates')
            or any(i['reason']!='automatic_goal_budget_exceeded' for i in issues)
            or not (issues or assessment.get('automatic_plan_available'))):
        return None
    return {**summary['preferred_input'], 'action':'preserve_existing_mates_for_motion_trial',
            'mate_writes':0,'native_preview_completed':False,'confirmation_token_created':False,
            'instruction':'仅当目标是按原连接运动且驱动符合用户意图，先正常结束体检，再用以上组件提示新建 motion 任务。核对原生候选轴线、速度、方向、行程和目标输出，按原流程确认后试算。若要求修配合，保留原规划限制。'}
