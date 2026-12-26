"""Frozen structure observations do not authorize unsupported mate writes."""
import hashlib,json,re
from pathlib import Path
from . import core

MAX_COMPONENTS=500
PAGE_SIZE=16
SNAPSHOT='只读装配结构快照.json'


def blockers(preflight):
    count=preflight.get('components')
    rows=[]
    if type(count) is int and count>128:
        rows.append({'code':'CONNECTION_WRITE_NODE_BUDGET','observed_nodes':count,'write_limit':128})
    rows += [{'code':'FLEXIBLE_SUBASSEMBLY_WRITE_UNVALIDATED','native_observation':s}
             for s in preflight.get('blockers',[]) if isinstance(s,str) and s.startswith('FLEXIBLE_SUBASSEMBLY_NOT_VALIDATED ')]
    rows += [{'code':'REFERENCED_CONFIGURATION_READ_ONLY','native_observation':s}
             for s in preflight.get('blockers',[]) if isinstance(s,str) and s.startswith('REFERENCED_CONFIGURATION_READ_ONLY ')]
    rows += [{'code':'SUPPRESSED_COMPONENT_READ_ONLY','native_observation':s}
             for s in preflight.get('blockers',[]) if isinstance(s,str) and s.startswith('SUPPRESSED_COMPONENT_READ_ONLY ')]
    return rows


def limited_leaf(inventory,review):
    """Identify one unshared path for an internal review. No motion or write approval."""
    issues=review.get('write_scope_blockers') or []
    layers=inventory.get('layers') or []
    if (inventory.get('inventory_complete') is not True or inventory.get('source_files_unchanged') is not True
            or not issues or review.get('component_count',501)>128 or review.get('in_place_review')
            or any(v.get('code')!='FLEXIBLE_SUBASSEMBLY_WRITE_UNVALIDATED' for v in issues)
            or any(r.get('shared_document_instances')!=1 or r.get('configuration_matched') is not True
                   or r.get('solving_mode') not in (0,1) for r in layers)):
        return None
    flex=[r for r in layers if r['solving_mode']==1]
    if len(flex)!=len(issues):return None
    row=max(flex,key=lambda r:r['instance'].count('/'))
    path=row['instance'].split('/')
    if {r['instance'] for r in flex}!={'/'.join(path[:i+1]) for i in range(len(path))}:return None
    definition=row.get('flexible_definition') or {}
    angles=definition.get('angle_limits') or []
    if (definition.get('status')!='document_observation' or len(angles)!=1 or angles[0].get('status')!='observed'
            or row.get('internal_fixed_components')!=1 or not 4<=row.get('internal_direct_components',0)<=32):
        return None
    return row


def _digest(snapshot,binding):
    return hashlib.sha256(json.dumps({'binding':str(binding),'snapshot':snapshot},sort_keys=True,
                                    ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8')).hexdigest()


def configuration_inventory(cs, layers, preflight):
    """Reconcile the two native passes before reporting nonactive occurrences."""
    reason = 'REFERENCED_CONFIGURATION_READ_ONLY'
    expected = {s.split(' ',1)[1] for s in preflight.get('blockers',[])
                if isinstance(s,str) and s.startswith(reason+' ')}
    observed = [v for v in layers if v.get('inventory_source')=='referenced_configuration_root']
    actual = {v.get('instance') for v in observed}
    by_id = {c['component_id']:c for c in cs}
    parents = {c.get('parent_component_id') for c in cs
               if c.get('parent_fixed_source')=='referenced_configuration_root'}
    def reject():
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','引用配置、实例清单或内部固定状态在两次原生观察间不一致，未用活动配置补齐。')
    if (actual != expected or len(actual)!=len(observed) or
            parents!={v['component_id'] for v in observed}):
        reject()
    if not observed:
        return None
    groups = []
    for layer in observed:
        cid = layer['component_id']
        cfg,active = layer.get('configuration'),layer.get('active_configuration')
        children = [c for c in cs if c.get('parent_component_id')==cid]
        if (not cfg or not active or active==cfg or not children or
                by_id[cid].get('instance')!=layer['instance'] or by_id[cid].get('configuration')!=cfg
                or layer.get('configuration_matched') is not False or layer.get('configuration_switched') is not False
                or layer.get('internal_mates') is not None or layer.get('scope_selectable') is not False
                or len(children)!=layer.get('internal_direct_components')
                or any(c.get('parent_referenced_configuration')!=cfg or c.get('parent_active_configuration')!=active
                       or c.get('parent_fixed_source')!='referenced_configuration_root' or
                       type(c.get('parent_document_fixed_component')) is not bool for c in children)
                or sum(c['parent_document_fixed_component'] for c in children)!=layer.get('internal_fixed_components')):
            reject()
        groups.append({k:layer[k] for k in ('instance','configuration','active_configuration',
                                          'internal_direct_components','internal_fixed_components')})
    nonactive_docs = {layer.get('document_path') for layer in observed if layer.get('document_path')}
    active_peers = [
        {k:layer[k] for k in ('instance','configuration','active_configuration',
                              'internal_direct_components','internal_fixed_components','internal_mates')}
        for layer in layers
        if layer.get('document_path') in nonactive_docs and layer.get('configuration_matched') is True
    ]
    return dict(nonactive_occurrences=len(groups),examples=groups[:8],
                matched_active_occurrences=len(active_peers),matched_active_examples=active_peers[:8],
                configuration_switched=False,nonactive_mate_inventory_verified=False,write_scope_allowed=False)


def _component(c):
    # Context IsFixed and owning-document IsFixed remain separate observations.
    return {k:c.get(k) for k in ('component_id','instance','parent_component_id','document_type','subassembly',
        'subassembly_solving','fixed_component','parent_document_fixed_component','fixed_flag_observation_scope',
        'configuration','loaded','suppressed','speedpak','parent_fixed_source',
        'parent_active_configuration','parent_referenced_configuration')}


def _limit_routes(prefix, pair, children, pins):
    # IMate2 describes a document. Join only direct, fully qualified occurrences.
    local = {c['instance'][len(prefix):]:c for c in children if c.get('document_type')==1
             and c['instance'].startswith(prefix)}
    roots = [n for n,c in local.items() if c.get('parent_document_fixed_component') is True]
    if len(roots)!=1 or any(type(c.get('parent_document_fixed_component')) is not bool for c in local.values()):
        return {}
    root, = roots
    def pin(x,y):
        return x!=y and pins.count(frozenset((x,y)))==1
    # An angular limit between opposite links of a four-bar is not a motor axis.
    if root in pair:
        moving, = set(pair)-{root}
        via = sorted(n for n in local if pin(root,n) and pin(moving,n))
        if len(via)!=2 or pin(root,moving):
            return {}
        return dict(topology='opposite_links_two_pivot_paths',local_support=prefix+root,
            moving_component_hint=prefix+moving,adjacent_reference_choices=[prefix+n for n in via],
            direct_drive_axis_proven=False,requires_output_review=True)
    if not pin(*pair):
        return {}
    matches=[]
    for output,moving in (pair,pair[::-1]):
        if not pin(root,output) or pin(root,moving):
            continue
        for link in local:
            if link not in pair and pin(root,link) and pin(moving,link):
                matches.append((output,moving,link))
    if len(matches)!=1:
        return {}
    output,moving,link=matches[0]
    return dict(topology='adjacent_links_four_pivot_path',local_support=prefix+root,
        moving_component_hint=prefix+moving,reference_component_hint=prefix+output,return_link=prefix+link,
        direct_drive_axis_proven=False,requires_output_review=True)


def _definition_review(definition, prefix, names):
    """Document dimensions only. A root datum never counts as a fixed part."""
    import math
    from ..assembly_connections import _line_matches
    result={}
    limits=[]
    skipped=definition.get('unreadable_limit_count',0)
    for family, keys in [('angle',('minimum_angle_rad','current_angle_rad','maximum_angle_rad')),
                         ('distance',('minimum_distance_m','distance_m','maximum_distance_m'))]:
        for r in definition.get(family+'_limits',[]):
            if family=='angle' and r.get('assembly_root_indices')==[]:
                continue  # ordinary pairs are covered by bound_angle_limits
            pair=r.get('components') or []
            roots=r.get('assembly_root_indices')
            values=[r.get(k) for k in keys]
            if (r.get('kind')!='limit_'+family or r.get('status')!='observed' or r.get('suppressed') is not False
                    or r.get('error')!=0 or r.get('warning') is not False or roots not in ([],[0],[1])
                    or len(pair)!=2 or pair[0]==pair[1] or not all(isinstance(n,str) and n and
                    ((prefix+n not in names) if i in roots else (prefix+n in names)) for i,n in enumerate(pair))
                    or not all(type(v) in (int,float) and math.isfinite(v) for v in values)
                    or not values[0]<=values[1]<=values[2]):
                skipped+=1
                continue
            limits.append(dict(kind=r['kind'],native_feature_id=r['native_feature_id'],
                instances=[prefix[:-1] if i in roots else prefix+n for i,n in enumerate(pair)],
                assembly_root_indices=roots,**dict(zip(keys,values))))
    if limits:
        result.update(definition_limits=limits[:4],definition_limit_count=len(limits),
                      dimension_scope='child_document_only_not_occurrence_or_available_travel')
    if skipped:result['unbound_or_unreadable_limits']=skipped
    pivots=[]
    for r in definition.get('concentric',[]):
        pair=r.get('components') or []
        if (len(pair)!=2 or pair[0]==pair[1] or not all(isinstance(n,str) and prefix+n in names for n in pair)
                or r.get('locked') is not False or r.get('error')!=0 or r.get('warning') is not False):continue
        axes=r.get('occurrence_axes') or []
        instances=[prefix+n for n in pair]
        matched=(len(axes)==2 and {a['instance'] for a in axes}==set(instances) and _line_matches(*axes))
        pivots.append(dict(native_feature_id=r['native_feature_id'],components=pair,coaxial_surfaces_observed=matched))
    if pivots and not definition.get('angle_limits'):
        result.update(unlocked_concentric_count=len(pivots),local_concentric_pairs=pivots[:3])
    return result


def flexible_review(inventory, components):
    """Bind document observations to occurrence names, never share pose conclusions."""
    from ..assembly_connections import _line_matches
    rows = [r for r in inventory.get('layers', []) if r.get('native_rigid') is False
            and r.get('solving_mode', 1) == 1]
    if not rows:
        return None
    by_id = {c['component_id']:c for c in components}
    flex = {r['component_id'] for r in rows}
    parents = {by_id[cid].get('parent_component_id') for cid in flex if cid in by_id}
    branches = []
    for r in rows:
        cid = r['component_id']
        occurrence = by_id.get(cid, {})
        children = [c for c in components if c.get('parent_component_id')==cid]
        shared = r.get('shared_document_instances', 0)>1
        matched = (inventory.get('inventory_complete') is True and r.get('configuration_matched') is True
                   and occurrence.get('instance')==r['instance'] and occurrence.get('subassembly_solving')==1
                   and occurrence.get('configuration')==r.get('configuration'))
        all_ancestors_flexible = True
        anc_cursor = occurrence.get('parent_component_id')
        seen_anc = {cid}
        while anc_cursor:
            if anc_cursor in seen_anc:
                all_ancestors_flexible = False
                break
            seen_anc.add(anc_cursor)
            anc = by_id.get(anc_cursor)
            if anc is None or anc.get('subassembly_solving') != 1:
                all_ancestors_flexible = False
                break
            anc_cursor = anc.get('parent_component_id')
        reasons = []
        if not matched:
            reasons.append('non_active_configuration_read_only')
        if not all_ancestors_flexible:
            reasons.append('rigid_ancestor_blocks_flexible_motion')
        if shared:
            reasons.append('shared_document_read_only')
        reasons.append('flexible_subassembly_root_write_blocked')
        item = dict(instance=r['instance'],configuration=r.get('configuration'),
                    active_configuration=r.get('active_configuration', r.get('configuration')),
                    matched=matched,
                    mate_inventory_scope='active_document_observed' if matched else 'non_active_configuration_unobserved',
                    read_only_reasons=reasons,
                    trial_drive_scope='read_only_review_required',
                    shared_document_instances=r.get('shared_document_instances'),
                    flexible_parent=occurrence.get('parent_component_id') in flex,
                    all_ancestors_flexible=all_ancestors_flexible,
                    has_flexible_children=cid in parents,internal_mates=r.get('internal_mates'),
                    direct_child_count=len(children),shared_document=shared,write_allowed=False)
        branches.append(item)
        definition = r.get('flexible_definition') or {}
        if not matched or definition.get('status')!='document_observation':
            continue
        prefix = r['instance']+'/'
        names = {c['instance'] for c in children if c.get('document_type')==1}
        item.update(_definition_review(definition,prefix,names))
        pins = [frozenset(p['components']) for p in definition.get('concentric',[]) if p.get('locked') is False
                and p.get('error',0)==0 and not p.get('warning')]
        coaxial_by_pair = {}
        for p in definition.get('concentric',[]):
            pair = p.get('components') or []
            if (len(pair)==2 and pair[0]!=pair[1] and p.get('error',0)==0 and not p.get('warning')
                    and all(isinstance(n,str) and prefix+n in names for n in pair)):
                coaxial_by_pair.setdefault(frozenset(pair), []).append(p)
        local_parts = {c['instance'][len(prefix):]: c for c in children if c.get('document_type')==1 and c['instance'].startswith(prefix)}
        local_fixed = [n for n, c in local_parts.items() if c.get('parent_document_fixed_component') is True]
        limits = []
        for limit in definition.get('angle_limits', []):
            pair = limit.get('components') or []
            if (limit.get('assembly_root_indices') or limit.get('error',0)!=0 or limit.get('warning') or
                    len(pair)!=2 or not all(isinstance(n,str) and n and prefix+n in names for n in pair)
                    or pair[0]==pair[1] or limit.get('status')!='observed' or limit.get('suppressed') is not False):
                continue
            route = _limit_routes(prefix,pair,children,pins)
            entry = dict(instances=[prefix+n for n in pair],native_feature_id=limit['native_feature_id'],
                minimum_angle_rad=limit['minimum_angle_rad'],maximum_angle_rad=limit['maximum_angle_rad'],
                unique_unlocked_concentric=pins.count(frozenset(pair))==1,
                **route)
            cur_ang=limit.get('current_angle_rad')
            if (isinstance(cur_ang,(int,float)) and not isinstance(cur_ang,bool) and cur_ang==cur_ang
                    and limit['minimum_angle_rad']<=cur_ang<=limit['maximum_angle_rad']):
                import math
                entry.update(
                    document_lower_margin_deg=round(math.degrees(cur_ang-limit['minimum_angle_rad']),6),
                    document_upper_margin_deg=round(math.degrees(limit['maximum_angle_rad']-cur_ang),6),
                    margin_scope='child_document_only_not_occurrence_or_available_travel')
            limits.append(entry)
            if entry['unique_unlocked_concentric'] or route.get('topology') in {'opposite_links_two_pivot_paths','adjacent_links_four_pivot_path'}:
                item['trial_drive_scope'] = 'scoped_flexible_rotary_trial_candidate'
        # Root-plane angle limits (assembly_root_indices in [0] / [1]) coupled to a fixed-base pivot
        root_angle_pivots = []
        if len(local_fixed) == 1:
            base_name = local_fixed[0]
            for limit in definition.get('angle_limits', []):
                roots = limit.get('assembly_root_indices') or []
                pair = limit.get('components') or []
                if (roots not in ([0], [1]) or limit.get('error',0)!=0 or limit.get('warning')
                        or limit.get('status')!='observed' or limit.get('suppressed') is not False
                        or len(pair)!=2 or not (limit.get('maximum_angle_rad',0) > limit.get('minimum_angle_rad',0))):
                    continue
                part_name = pair[1 - roots[0]]
                if not isinstance(part_name, str) or prefix+part_name not in names:
                    continue
                linked = {part_name}
                for key in coaxial_by_pair:
                    if part_name in key:
                        linked.update(key)
                pivot_movers = sorted(n for n in linked if n != base_name and pins.count(frozenset((n, base_name))) == 1)
                if len(pivot_movers) == 1:
                    rp_entry = dict(
                        native_feature_id=limit['native_feature_id'],
                        limit_part=prefix+part_name,
                        moving_component_hint=prefix+pivot_movers[0],
                        reference_component_hint=prefix+base_name,
                        minimum_angle_rad=limit['minimum_angle_rad'],
                        maximum_angle_rad=limit['maximum_angle_rad'],
                        assembly_root_indices=roots,
                    )
                    cur_ang=limit.get('current_angle_rad')
                    if (isinstance(cur_ang,(int,float)) and not isinstance(cur_ang,bool) and cur_ang==cur_ang
                            and limit['minimum_angle_rad']<=cur_ang<=limit['maximum_angle_rad']):
                        import math
                        rp_entry.update(
                            document_lower_margin_deg=round(math.degrees(cur_ang-limit['minimum_angle_rad']),6),
                            document_upper_margin_deg=round(math.degrees(limit['maximum_angle_rad']-cur_ang),6),
                            margin_scope='child_document_only_not_occurrence_or_available_travel')
                    root_angle_pivots.append(rp_entry)
                    item['trial_drive_scope'] = 'scoped_flexible_rotary_trial_candidate'
        if root_angle_pivots:
            item['root_plane_angle_limits'] = root_angle_pivots[:4]
        # Distance-limited linear actuators (coaxial sliders or planar-prismatic rails)
        dist_limits = []
        for limit in definition.get('distance_limits', []):
            pair = limit.get('components') or []
            if (limit.get('assembly_root_indices') or limit.get('error',0)!=0 or limit.get('warning')
                    or limit.get('status')!='observed' or limit.get('suppressed') is not False
                    or len(pair)!=2 or pair[0]==pair[1] or not all(isinstance(n,str) and n and prefix+n in names for n in pair)
                    or not (limit.get('maximum_distance_m',0) > limit.get('minimum_distance_m',0))):
                continue
            guides = coaxial_by_pair.get(frozenset(pair)) or []
            planar_guide = limit.get('planar_prismatic_guide') is True and bool(limit.get('axis_global'))
            if not guides and not planar_guide:
                continue
            fixed_in_pair = [n for n in pair if n in local_fixed]
            if len(fixed_in_pair) == 1:
                ref_name = fixed_in_pair[0]
                mov_name = pair[1] if pair[0] == ref_name else pair[0]
            else:
                mov_name, ref_name = pair[0], pair[1]
            entry = dict(
                instances=[prefix+n for n in pair],
                native_feature_id=limit['native_feature_id'],
                guide_kind='coaxial' if guides else 'planar_prismatic',
                moving_component_hint=prefix+mov_name,
                reference_component_hint=prefix+ref_name,
                minimum_distance_m=limit['minimum_distance_m'],
                maximum_distance_m=limit['maximum_distance_m'],
                distance_m=limit.get('distance_m'),
            )
            cur_d=limit.get('distance_m')
            if (isinstance(cur_d,(int,float)) and not isinstance(cur_d,bool) and cur_d==cur_d
                    and limit['minimum_distance_m']<=cur_d<=limit['maximum_distance_m']):
                entry.update(
                    document_lower_margin_mm=round((cur_d-limit['minimum_distance_m'])*1000.0,6),
                    document_upper_margin_mm=round((limit['maximum_distance_m']-cur_d)*1000.0,6),
                    margin_scope='child_document_only_not_occurrence_or_available_travel')
            if guides:
                entry['coaxial_guide_feature_id'] = guides[0]['native_feature_id']
            dist_limits.append(entry)
            if item['trial_drive_scope'] == 'read_only_review_required':
                item['trial_drive_scope'] = 'scoped_flexible_linear_trial_candidate'
        if dist_limits:
            item['bound_distance_limits'] = dist_limits[:4]
        # Continuous rotary fixed-base actuators without angle/distance limits (e.g., motors, ball screws, bearing-mounted shafts)
        cont_pivots = []
        if (not definition.get('angle_limits') and not definition.get('distance_limits')
                and len(local_fixed) == 1):
            base_name = local_fixed[0]
            if len(pins) == 1:
                only_pin = next(iter(pins))
                if base_name in only_pin:
                    mov_name = next(n for n in only_pin if n != base_name)
                    raw_pin = coaxial_by_pair.get(only_pin, [None])[0]
                    if raw_pin and raw_pin.get('locked') is False and len(raw_pin.get('occurrence_axes') or []) == 2:
                        cont_pivots.append(dict(
                            native_feature_id=raw_pin['native_feature_id'],
                            mate_kind=raw_pin.get('mate_kind', 'concentric'),
                            moving_component_hint=prefix+mov_name,
                            reference_component_hint=prefix+base_name,
                        ))
                        if item['trial_drive_scope'] == 'read_only_review_required':
                            item['trial_drive_scope'] = 'scoped_flexible_rotary_trial_candidate'
            else:
                valid_concs = []
                for p in definition.get('concentric', []):
                    pair = p.get('components') or []
                    axes = p.get('occurrence_axes') or []
                    if (p.get('locked') is False and p.get('error', 0) == 0 and not p.get('warning')
                            and len(pair) == 2 and pair[0] != pair[1]
                            and len(axes) == 2 and _line_matches(axes[0], axes[1])):
                        valid_concs.append((pair[0], pair[1], axes[0], p))
                clusters = []
                for u, v, ax, raw in valid_concs:
                    placed = False
                    for cl in clusters:
                        if _line_matches(cl['rep'], ax):
                            cl['edges'].append((u, v, raw))
                            placed = True
                            break
                    if not placed:
                        clusters.append(dict(rep=ax, edges=[(u, v, raw)]))
                for cl in clusters:
                    adj = {}
                    for u, v, raw in cl['edges']:
                        adj.setdefault(u, set()).add(v)
                        adj.setdefault(v, set()).add(u)
                    if base_name not in adj:
                        continue
                    direct_n = adj[base_name]
                    hop1 = {w for mid in direct_n for w in adj.get(mid, ()) if w != base_name}
                    candidates = [n for n in (direct_n | hop1) if prefix+n in names and n != base_name]
                    ranked = sorted(candidates, key=lambda n: (-len(adj.get(n, ())), n))
                    if ranked and len(adj.get(ranked[0], ())) >= 3 and (len(ranked) == 1 or len(adj.get(ranked[0], ())) > len(adj.get(ranked[1], ()))):
                        hub = ranked[0]
                        via = sorted(direct_n & adj.get(hub, set())) if hub not in direct_n else []
                        cont_pivots.append(dict(
                            mate_kind='coaxial_bearing_chain' if via else 'coaxial_shaft_hub',
                            moving_component_hint=prefix+hub,
                            reference_component_hint=prefix+base_name,
                            coaxial_degree=len(adj[hub]),
                            coaxial_hop_via=[prefix+m for m in via] if via else [],
                        ))
                        if item['trial_drive_scope'] == 'read_only_review_required':
                            item['trial_drive_scope'] = 'scoped_flexible_rotary_trial_candidate'
        elif (not definition.get('angle_limits') and not definition.get('distance_limits')
              and len(local_fixed) == 0 and len(local_parts) == 2 and len(definition.get('concentric') or []) == 1):
            raw_pin = definition['concentric'][0]
            pair = raw_pin.get('components') or []
            axes = raw_pin.get('occurrence_axes') or []
            ref_name = raw_pin.get('datum_grounded_reference')
            if (raw_pin.get('locked') is False and raw_pin.get('error', 0) == 0 and not raw_pin.get('warning')
                    and raw_pin.get('axial_locked') is True and ref_name in pair and len(pair) == 2 and pair[0] != pair[1]
                    and all(isinstance(n, str) and prefix+n in names for n in pair)
                    and len(axes) == 2
                    and {a.get('instance') for a in axes} == {prefix+pair[0], prefix+pair[1]}
                    and _line_matches(axes[0], axes[1])):
                mov_name = pair[1] if pair[0] == ref_name else pair[0]
                cont_pivots.append(dict(
                    native_feature_id=raw_pin['native_feature_id'],
                    mate_kind='datum_grounded_rotary_swivel',
                    moving_component_hint=prefix+mov_name,
                    reference_component_hint=prefix+ref_name,
                    datum_grounded_root_mates=raw_pin.get('datum_grounded_root_mates'),
                ))
                if item['trial_drive_scope'] == 'read_only_review_required':
                    item['trial_drive_scope'] = 'scoped_flexible_rotary_trial_candidate'
        if cont_pivots:
            item['continuous_rotary_pivots'] = cont_pivots[:4]
        # Unbounded 2-part coaxial linear sliders (e.g., gas springs / pneumatic cylinders without internal distance limits)
        unbounded_sliders = []
        if (not definition.get('angle_limits') and not definition.get('distance_limits')
                and len(local_parts) == 2 and len(definition.get('concentric') or []) == 1):
            for p in definition.get('concentric', []):
                pair = p.get('components') or []
                axes = p.get('occurrence_axes') or []
                if (p.get('error', 0) == 0 and not p.get('warning')
                        and (p.get('unbounded_coaxial_slider') is True or p.get('anti_rotation_planar_guide') is True)
                        and len(pair) == 2 and pair[0] != pair[1]
                        and all(isinstance(n, str) and prefix+n in names for n in pair)
                        and len(axes) == 2
                        and {a.get('instance') for a in axes} == {prefix+pair[0], prefix+pair[1]}
                        and _line_matches(axes[0], axes[1])):
                    fixed_in_pair = [n for n in pair if n in local_fixed]
                    if len(fixed_in_pair) == 1:
                        ref_name = fixed_in_pair[0]
                        mov_name = pair[1] if pair[0] == ref_name else pair[0]
                    else:
                        mov_name, ref_name = pair[0], pair[1]
                    unbounded_sliders.append(dict(
                        native_feature_id=p['native_feature_id'],
                        mate_kind=p.get('mate_kind', 'concentric'),
                        guide_kind='unbounded_coaxial_anti_rotation_slider' if p.get('anti_rotation_planar_guide') is True else 'unbounded_coaxial_cylinder_slider',
                        moving_component_hint=prefix+mov_name,
                        reference_component_hint=prefix+ref_name,
                        coaxial_guide_feature_id=p['native_feature_id'],
                        max_trial_travel_mm=3.0,
                        limit_status='no_native_distance_limit_bounded_trial_only',
                    ))
                    if item['trial_drive_scope'] == 'read_only_review_required':
                        item['trial_drive_scope'] = 'scoped_flexible_linear_trial_candidate'
        if unbounded_sliders:
            item['unbounded_coaxial_sliders'] = unbounded_sliders[:4]
        # Unbounded 2-part planar-prismatic linear guides (e.g., linear rails / cross-roller guides with rank-2 planar or width mates)
        unbounded_prismatic = []
        if (all_ancestors_flexible and not definition.get('angle_limits') and not definition.get('distance_limits')
                and not definition.get('concentric') and len(local_parts) == 2):
            for s in definition.get('unbounded_prismatic_sliders', []):
                pair = s.get('components') or []
                ax = s.get('axis_global')
                if (len(pair) == 2 and pair[0] != pair[1]
                        and all(isinstance(n, str) and prefix+n in names for n in pair)
                        and isinstance(ax, list) and len(ax) == 3
                        and s.get('axial_locked') is False):
                    fixed_in_pair = [n for n in pair if n in local_fixed]
                    if len(fixed_in_pair) == 1:
                        ref_name = fixed_in_pair[0]
                        mov_name = pair[1] if pair[0] == ref_name else pair[0]
                    else:
                        mov_name, ref_name = pair[0], pair[1]
                    unbounded_prismatic.append(dict(
                        guide_kind='unbounded_planar_prismatic_slider',
                        moving_component_hint=prefix+mov_name,
                        reference_component_hint=prefix+ref_name,
                        axis_global=ax,
                        planar_mate_count=s.get('planar_mate_count'),
                        max_trial_travel_mm=3.0,
                        limit_status='no_native_distance_limit_bounded_trial_only',
                    ))
                    if item['trial_drive_scope'] == 'read_only_review_required':
                        item['trial_drive_scope'] = 'scoped_flexible_linear_trial_candidate'
        if unbounded_prismatic:
            item['unbounded_prismatic_sliders'] = unbounded_prismatic[:4]
        if not all_ancestors_flexible:
            item['trial_drive_scope'] = 'read_only_review_required'
        item.update(bound_angle_limits=limits[:4],bound_angle_limit_count=len(limits),
                    document_limit_count=len(definition.get('angle_limits',[])),occurrence_pose_verified=False)
    branches.sort(key=lambda b: 0 if b.get('trial_drive_scope') != 'read_only_review_required' else 1)
    return dict(count=len(rows),shared_occurrence_count=sum(b['shared_document'] for b in branches),
                branches=branches[:8],truncated=len(rows)>8,motion_verified=False,write_dispatched=False,
                instruction='按完整实例路径核对子装配内部连接。文档限位不代表实例当前姿态或可用行程。未锁转同心配合不证明可转动，轴线未核实不得驱动。共享件先逐侧试算，禁止直接改写共享定义。缺项先在独立副本复核，回装后须重新验证总装。')


def _page(snapshot,kind,offset,snapshot_id):
    rows=snapshot[kind];end=min(offset+PAGE_SIZE,len(rows))
    return {'collection':kind,'snapshot_id':snapshot_id,'rows':rows[offset:end],
            'range_start':offset,'range_end_exclusive':end,'total_count':len(rows),
            'next_cursor':snapshot_id+':'+kind+':'+str(end) if end<len(rows) else None,
            'collection_suffix_complete':end==len(rows),'all_structure_pages_completed':False,
            'completeness_scope':'this_collection_suffix_only_not_other_collection_or_previous_pages',
            'native_calls':False,'write_dispatched':False,'observation_scope':'frozen_prepare_snapshot_not_live_CAD_state'}


def discover(session,preflight,reference_issue=None):
    expected=preflight.get('components')
    if type(expected) is not int or not 1<=expected<=MAX_COMPONENTS:
        raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','只读结构体检限500节点；写入仍限128节点。',
                             {'observed_nodes':expected,'readonly_limit':MAX_COMPONENTS,'write_limit':128,'write_dispatched':False})
    inspection=session.call('inspect_model',model_id=session.model,detail_level='full')
    cs=inspection['components'];ids=[c.get('component_id') for c in cs]
    if len(cs)!=expected or len(set(ids))!=len(cs) or not all(isinstance(i,str) and i for i in ids) or inspection.get('source_files_unchanged') is not True:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','只读组件数量、身份或源文件核对不一致，未登记为完成。')
    # Restore uses this exact full frame, including all native mates. A compact
    # presentation or a components-only reply must never become its baseline.
    session.initial_inspection=inspection;session.connection_survey=inspection
    native=session.call('_survey_connection_layers',model_id=session.model)
    if native.get('inventory_complete') is not True or len(native.get('layers',[]))>MAX_COMPONENTS:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','原生层级清单不完整，未静默截断。')
    layer_rows=native['layers'];layer_ids=[r.get('component_id') for r in layer_rows]
    if len(set(layer_ids))!=len(layer_ids) or set(layer_ids)-set(ids) or native.get('source_files_unchanged') is not True:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','层级身份或源文件与完整组件快照不匹配。')
    config_review=configuration_inventory(cs,layer_rows,preflight)
    session.assembly_layers=native
    snapshot={'components':[_component(c) for c in cs],
              'layers':[{**r,'scope_selectable':False,'internal_completeness_certified':False,
                         'readonly_task_does_not_authorize_layer_selection':True} for r in native['layers']],
              'component_count':len(cs),'mate_count':len(inspection['mates']),
              'native_mate_health':inspection.get('mate_health'),'preflight_mate_health':preflight.get('mate_health'),
              'write_scope_blockers':blockers(preflight),
              'native_reference_identity_issue':reference_issue,'geometry_survey_performed':False,
              'source_files_unchanged':True,'configuration':inspection.get('configuration')}
    inplace=inspection.get('in_place_mates') or []
    if (reference_issue or {}).get('reason')=='native_in_place_mate_not_in_signature':
        if not inplace or len(inplace)!=reference_issue.get('native_in_place_count'):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','就地配合数量前后不一致，未认证调查结果。')
    elif reference_issue is not None:
        snapshot['write_scope_blockers'].append({'code':'EXISTING_MATE_REFERENCE_IDENTITY_UNAVAILABLE',
                                                'native_observation':reference_issue})
    if inplace:
        snapshot['in_place_mates']=inplace
        snapshot['write_scope_blockers'].append({'code':'IN_PLACE_MATE_NOT_MODELLED','count':len(inplace)})
    sid=_digest(snapshot,session.folder.parent.absolute());core.write(session.folder/SNAPSHOT,snapshot)
    core.write(session.folder/'只读结构完整原生检查.json',inspection)
    pages={kind:_page(snapshot,kind,0,sid) for kind in ('components','layers')}
    queries=[{'tool':'get_mechanism_task','arguments':{'structure_cursor':p['next_cursor']}}
             for p in pages.values() if p['next_cursor']]
    summary={'mode':'readonly_structure','snapshot_id':sid,'component_count':len(cs),'mate_count':len(inspection['mates']),
             'layer_count':len(snapshot['layers']),'component_inventory_captured':True,'geometry_survey_performed':False,
             'write_scope_allowed':False,'write_scope_blockers':snapshot['write_scope_blockers'],
             'native_mate_health':snapshot['native_mate_health'],'pages':pages,'pending_queries':queries,
             'native_reference_identity_issue':reference_issue,
             'all_structure_pages_completed':False,'full_snapshot_path':str(session.folder/SNAPSHOT)}
    if config_review:summary['configuration_inventory']=config_review
    omitted_suppressed=list(preflight.get('omitted_suppressed_instances') or native.get('omitted_suppressed_instances') or [])
    if omitted_suppressed:
        snapshot['omitted_suppressed_instances']=omitted_suppressed
        summary['omitted_suppressed_instances']=omitted_suppressed[:32]
        summary['omitted_suppressed_count']=len(omitted_suppressed)
    review={'status':'readonly_structure_review','mode':'readonly_structure','complete':False,
            'component_inventory_complete':True,'component_count':len(cs),'mate_count':len(inspection['mates']),
            'native_mate_health':snapshot['native_mate_health'],'write_scope_allowed':False,
            'write_scope_blockers':snapshot['write_scope_blockers'],'write_dispatched':False,
            'global_DOF':None,'all_mates_sufficient':None,'motion_verified':False,'native_motion_study_solved':False}
    if inplace:
        agreed=[row for row in inplace if len(set(row.get('parent_components',[])))==2
                and set(row['parent_components'])==set(row.get('member_instances',[]))]
        review['in_place_review']={'ordinary_mate_count':len(inspection['mates']),'in_place_count':len(inplace),
              'observed_mate_feature_count':len(inspection['mates'])+len(inplace),
              'cross_checked_pairs':len(agreed),'health_issue_count':sum(bool(row.get('error') or row.get('warning')) for row in inplace),
              'membership_scope':'matching_native_parents_and_member_features_not_joint_or_DOF_proof',
              'features':inplace[:16],'truncated':len(inplace)>16,'write_scope_allowed':False,
              'ordinary_mate_health_excludes_in_place':True,'mechanical_function_proven':False}
    session.readonly_constraint_inventory=True
    session.connection_draft={'status':'not_generated_readonly_structure','candidates':[],
        'candidate_search_performed':False,'no_candidates_does_not_prove_no_missing_mates':True,'next_cursor':None}
    return {'connection_review':review,'connection_draft':session.connection_draft,
        'assembly_overview':{'status':'readonly_structure_not_joint_recommendations','component_count':len(cs),
            'accounting_complete':True,'write_scope_allowed':False,'mechanical_intent_inferred':False},
        'assembly_layers':{**{k:v for k,v in native.items() if k!='layers'},'layers':pages['layers']['rows'],
            'layers_total':len(snapshot['layers']),'layers_truncated':len(snapshot['layers'])>PAGE_SIZE,
            'next_cursor':pages['layers']['next_cursor'],'readonly_structure':True,'write_scope_allowed':False,
            'all_layers_completed':False},'constraint_structure':summary}


def publish(engine,task,value):
    structure=value['constraint_structure'];task['constraint_structure']=structure
    task['confirmation_required']=False
    for query in structure['pending_queries']:query['arguments']['task_id']=task['task_id']
    task['next_action']=structure['pending_queries'][0] if structure['pending_queries'] else {
        'tool':'finish_mechanism_task','arguments':{'task_id':task['task_id']}}
    task['next_action']={**task['next_action'],'automatic_retry':False,
        'instruction':'当前只读体检已记录组件、原生配合健康和刚性/柔性层级；保留components与layers两队分页待办，末页不代表整模型完成。'
        '几何缺项、全局自由度及配合充分性未认证，写入仍要求现有配合参考身份完整，且受128节点和原刚性边界限制。'
        'AI解释阻断后finish恢复；若另选独立子文档，先结束本任务再准备新副本，不自动改柔性、配置或原文件。'}


def require_write_scope(task):
    review=task.get('connection_review') or {}
    if review.get('write_scope_allowed') is False:
        raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','当前仅通过只读结构体检，不允许在本任务预演、选择内部写入范围或执行配合。',
            {'write_scope_blockers':review.get('write_scope_blockers',[]),'readonly_structure_available':True,
             'write_dispatched':False,'automatic_retry':False,'next_tool':'get_mechanism_task'})


def page(task,cursor):
    if (task.get('constraint_structure') or {}).get('mode')!='readonly_structure':
        raise core.StopBatch('CONNECTION_INTENT_INVALID','本任务没有只读结构分页快照。')
    match=re.fullmatch(r'([a-f0-9]{64}):(components|layers):([0-9]{1,3})',cursor or '')
    if not match:raise core.StopBatch('CONNECTION_INTENT_INVALID','结构游标格式无效，不混用配合草案游标。')
    folder=core.no_links(Path(task['directory']))
    try:snapshot=core.read(folder/'session'/SNAPSHOT)
    except (OSError,ValueError) as error:raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','保存的结构快照不可读，未访问CAD或重建现场。',{'error_type':type(error).__name__}) from error
    sid=_digest(snapshot,folder.absolute())
    if sid!=task['constraint_structure']['snapshot_id']:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','保存的只读结构快照发生变化，未继续分页或访问CAD。')
    if match[1]!=sid:raise core.StopBatch('CONNECTION_INTENT_INVALID','结构游标与任务快照不匹配。')
    offset=int(match[3]);kind=match[2]
    if offset<1 or offset>=len(snapshot[kind]) or offset%PAGE_SIZE:
        raise core.StopBatch('CONNECTION_INTENT_INVALID','结构游标超出当前集合或不在页边界。')
    return {'task_id':task['task_id'],'constraint_structure_page':_page(snapshot,kind,offset,sid),
            'instruction':'仅本集合的当前后缀页；AI累计前页并保留另一集合待办，不用末页宣告全部结构完成。'}
