from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from file_handlers.rsz.rsz_data_types import (
    ArrayData,
    BoolData,
    ObjectData,
    RawBytesData,
    ResourceData,
    StringData,
    UserDataData,
    get_type_class,
    is_array_type,
    is_reference_type,
)
from file_handlers.rsz.rsz_file import RSZUserDataInfo, RszInstanceInfo
from file_handlers.rsz.rsz_instance_operations import RszInstanceOperations
from file_handlers.rsz.utils.rsz_field_utils import (
    shift_references_above_threshold,
    update_references_with_mapping,
)


@dataclass
class ResolvedField:
    instance_id: int
    field_name: str
    field_obj: Any


class HeadlessRszEditor:
    """Minimal non-Qt editing layer for RszFile."""

    def __init__(self, rsz_file, type_registry):
        self.scn = rsz_file
        self.type_registry = type_registry

    def _parse_crc_value(self, crc_value):
        if isinstance(crc_value, int):
            return crc_value
        if isinstance(crc_value, str):
            if crc_value.startswith("0x") or any(char in crc_value.lower() for char in "abcdef"):
                return int(crc_value, 16)
            return int(crc_value, 10)
        return 0

    def _create_default_field(self, data_class, original_type, is_array=False, field_size=1):
        if is_array:
            return ArrayData([], data_class, original_type)
        if data_class == ObjectData:
            return ObjectData(0, original_type)
        if data_class == UserDataData:
            return UserDataData(0, "", original_type)
        if data_class == RawBytesData:
            return RawBytesData(bytes(field_size), field_size, original_type)
        return data_class()

    def _initialize_new_instance(self, type_id, type_info):
        if type_id == 0 or not type_info:
            raise ValueError(f"Invalid type for new instance: {type_id}")
        new_instance = RszInstanceInfo()
        new_instance.type_id = type_id
        crc = self._parse_crc_value(type_info.get("crc", 0))
        if crc == 0:
            raise ValueError(f"CRC is 0 for type_id={type_id}")
        new_instance.crc = crc
        return new_instance

    def _initialize_fields_from_type_info(self, fields_dict, type_info, rui=None, instance_id=None):
        for field_def in type_info.get("fields", []):
            field_name = field_def.get("name", "")
            if not field_name:
                continue
            field_type = field_def.get("type", "unknown").lower()
            field_size = field_def.get("size", 4)
            field_native = field_def.get("native", False)
            field_array = field_def.get("array", False)
            field_align = field_def.get("align", 4)
            field_orig_type = field_def.get("original_type", "")
            field_class = get_type_class(
                field_type,
                field_size,
                field_native,
                field_array,
                field_align,
                field_orig_type,
                field_name,
            )
            field_obj = self._create_default_field(field_class, field_orig_type, field_array, field_size)
            field_obj.orig_type = field_orig_type
            if isinstance(field_obj, ArrayData):
                field_obj._owning_context = rui
                field_obj._owning_instance_id = instance_id
                field_obj._owning_field = field_name
                field_obj._container_context = rui
                field_obj._container_parent_id = instance_id
                field_obj._container_field = field_name
            fields_dict[field_name] = field_obj

    def _rebind_array_ownership(self, fields_dict, instance_id):
        for field_name, field_obj in fields_dict.items():
            if not isinstance(field_obj, ArrayData):
                continue
            field_obj._owning_context = None
            field_obj._owning_instance_id = instance_id
            field_obj._owning_field = field_name
            field_obj._container_context = None
            field_obj._container_parent_id = instance_id
            field_obj._container_field = field_name
            self._refresh_array_indices(field_obj)

    def _link_parent_child(self, parent_instance_id: int | None, child_instance_id: int):
        if child_instance_id not in self.scn.instance_hierarchy:
            self.scn.instance_hierarchy[child_instance_id] = {"children": [], "parent": None}

        current_parent = self.scn.instance_hierarchy[child_instance_id].get("parent")
        if current_parent is not None and current_parent in self.scn.instance_hierarchy:
            siblings = self.scn.instance_hierarchy[current_parent].setdefault("children", [])
            if child_instance_id in siblings:
                siblings.remove(child_instance_id)

        self.scn.instance_hierarchy[child_instance_id]["parent"] = parent_instance_id

        if parent_instance_id is None:
            return

        if parent_instance_id not in self.scn.instance_hierarchy:
            self.scn.instance_hierarchy[parent_instance_id] = {"children": [], "parent": None}
        children = self.scn.instance_hierarchy[parent_instance_id].setdefault("children", [])
        if child_instance_id not in children:
            children.append(child_instance_id)

    def _shift_userdata_references(self, index):
        updated_userdata_set = set()
        for id_value in getattr(self.scn, "_rsz_userdata_set", set()):
            updated_userdata_set.add(id_value + 1 if id_value >= index else id_value)
        self.scn._rsz_userdata_set = updated_userdata_set

        updated_userdata_dict = {}
        for id_value, rui in getattr(self.scn, "_rsz_userdata_dict", {}).items():
            new_id = id_value + 1 if id_value >= index else id_value
            updated_userdata_dict[new_id] = rui
        self.scn._rsz_userdata_dict = updated_userdata_dict

        for rui in getattr(self.scn, "rsz_userdata_infos", []):
            if rui.instance_id >= index:
                rui.instance_id += 1

    def _insert_instance_and_update_references(self, index, instance):
        if index >= len(self.scn.instance_infos):
            self.scn.instance_infos.append(instance)
            return

        self.scn.instance_infos.insert(index, instance)

        for idx in range(len(self.scn.object_table)):
            if self.scn.object_table[idx] >= index:
                self.scn.object_table[idx] += 1

        updated_elements = {}
        for instance_id, fields in self.scn.parsed_elements.items():
            new_id = instance_id + 1 if instance_id >= index else instance_id
            shift_references_above_threshold(fields, index, 1)
            updated_elements[new_id] = fields
        self.scn.parsed_elements = updated_elements

        updated_hierarchy = {}
        for instance_id, data in self.scn.instance_hierarchy.items():
            new_id = instance_id + 1 if instance_id >= index else instance_id
            updated_children = [child + 1 if child >= index else child for child in data["children"]]
            parent = data["parent"]
            if parent is not None and parent >= index:
                parent += 1
            updated_hierarchy[new_id] = {"children": updated_children, "parent": parent}
        self.scn.instance_hierarchy = updated_hierarchy

        self._shift_userdata_references(index)

    def _calculate_insertion_index(self, parent_instance_id, parent_field_name):
        insertion_index = parent_instance_id
        if parent_instance_id >= len(self.scn.instance_infos):
            return insertion_index

        parent_type_id = self.scn.instance_infos[parent_instance_id].type_id
        parent_type_info = self.type_registry.get_type_info(parent_type_id)
        if not parent_type_info or "fields" not in parent_type_info:
            return insertion_index

        field_indices = {field["name"]: idx for idx, field in enumerate(parent_type_info["fields"])}
        target_pos = field_indices.get(parent_field_name, -1)
        if target_pos < 0:
            return insertion_index

        min_later_ref = float("inf")
        processed_ids = set()

        def collect_references(instance_id, target_position=-1):
            nonlocal min_later_ref
            if instance_id in processed_ids:
                return
            processed_ids.add(instance_id)
            if instance_id not in self.scn.parsed_elements:
                return
            if instance_id >= len(self.scn.instance_infos):
                return

            inst_type_id = self.scn.instance_infos[instance_id].type_id
            inst_type_info = self.type_registry.get_type_info(inst_type_id)
            if not inst_type_info or "fields" not in inst_type_info:
                return

            inst_field_indices = {field["name"]: idx for idx, field in enumerate(inst_type_info["fields"])}
            for field_name, field_data in self.scn.parsed_elements[instance_id].items():
                field_pos = inst_field_indices.get(field_name, -1)
                if instance_id == parent_instance_id and field_pos <= target_position:
                    continue

                if is_reference_type(field_data):
                    ref_id = field_data.value
                    if ref_id > 0:
                        min_later_ref = min(min_later_ref, ref_id)
                        collect_references(ref_id)
                elif is_array_type(field_data):
                    for element in field_data.values:
                        if is_reference_type(element) and element.value > 0:
                            min_later_ref = min(min_later_ref, element.value)
                            collect_references(element.value)

        collect_references(parent_instance_id, target_pos)
        if min_later_ref != float("inf"):
            insertion_index = min_later_ref
        return insertion_index

    def _collect_all_nested_objects(self, root_instance_id):
        nested = RszInstanceOperations.collect_all_nested_objects(
            self.scn.parsed_elements,
            root_instance_id,
            self.scn.object_table,
        )
        nested.add(root_instance_id)
        return nested

    def _calculate_array_element_insertion_index(self, parent_instance_id, parent_field_name):
        base_index = self._calculate_insertion_index(parent_instance_id, parent_field_name)
        array_data = None
        if parent_instance_id in self.scn.parsed_elements:
            array_data = self.scn.parsed_elements[parent_instance_id].get(parent_field_name)
        if not isinstance(array_data, ArrayData):
            return base_index

        if array_data.values:
            max_instance_id = 0
            for element in array_data.values:
                if is_reference_type(element) and element.value > 0:
                    max_instance_id = max(max_instance_id, element.value)
                    nested_ids = self._collect_all_nested_objects(element.value)
                    if nested_ids:
                        max_instance_id = max(max_instance_id, max(nested_ids))
            if max_instance_id > 0:
                return max_instance_id + 1
        return base_index

    def _calculate_array_element_insertion_index_for_position(
        self,
        parent_instance_id: int,
        parent_field_name: str,
        element_index: int | None,
    ) -> int:
        array_data = self.resolve_array(parent_instance_id, parent_field_name)
        if element_index is None or element_index >= len(array_data.values):
            return self._calculate_array_element_insertion_index(parent_instance_id, parent_field_name)
        if element_index < 0:
            raise IndexError(f"Array index out of range: {element_index}")

        candidate_ids: list[int] = []
        for element in array_data.values[element_index:]:
            if not is_reference_type(element) or element.value <= 0:
                continue
            nested_ids = self._collect_all_nested_objects(element.value)
            candidate_ids.append(min(nested_ids) if nested_ids else element.value)

        if candidate_ids:
            return min(candidate_ids)
        return self._calculate_array_element_insertion_index(parent_instance_id, parent_field_name)

    def resolve_array(self, parent_instance_id: int, field_name: str) -> ArrayData:
        if parent_instance_id not in self.scn.parsed_elements:
            raise KeyError(f"Instance {parent_instance_id} has no parsed fields.")
        array_data = self.scn.parsed_elements[parent_instance_id].get(field_name)
        if not isinstance(array_data, ArrayData):
            raise TypeError(f"{parent_instance_id}.{field_name} is not an ArrayData field.")
        return array_data

    def _build_dependency_graph(self, instance_ids: set[int]) -> dict[int, set[int]]:
        graph: dict[int, set[int]] = {}
        for instance_id in instance_ids:
            fields = self.scn.parsed_elements.get(instance_id, {})
            refs = RszInstanceOperations.find_object_references(fields)
            graph[instance_id] = {ref_id for ref_id in refs if ref_id in instance_ids and ref_id != instance_id}
        return graph

    def _refresh_array_indices(self, array_data: ArrayData):
        for index, element in enumerate(array_data.values):
            if hasattr(element, "_container_index"):
                element._container_index = index
            if hasattr(element, "_container_array"):
                element._container_array = array_data

    def _clone_value(self, value):
        if isinstance(value, dict):
            return {key: self._clone_value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._clone_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self._clone_value(item) for item in value)
        if isinstance(value, memoryview):
            return bytes(value)
        if isinstance(value, ArrayData):
            cloned = ArrayData([], value.element_class, value.orig_type)
            cloned.values = [self._clone_value(item) for item in value.values]
            for attr_name in (
                "_owning_context",
                "_owning_instance_id",
                "_owning_field",
                "_container_context",
                "_container_parent_id",
                "_container_field",
            ):
                if hasattr(value, attr_name):
                    setattr(cloned, attr_name, getattr(value, attr_name))
            return cloned
        if hasattr(value, "__dict__") or hasattr(value, "__slots__"):
            cloned = copy.copy(value)
            slot_names = getattr(type(value), "__slots__", [])
            if isinstance(slot_names, str):
                slot_names = [slot_names]
            for name in slot_names:
                if hasattr(value, name):
                    setattr(cloned, name, self._clone_value(getattr(value, name)))
            if hasattr(value, "__dict__"):
                for name, item in vars(value).items():
                    setattr(cloned, name, self._clone_value(item))
            return cloned
        return value

    def _ensure_header_userdata_string(self, string_value: str, type_id: int | None = None, crc_value: int | None = None):
        for userdata_info in getattr(self.scn, "userdata_infos", []) or []:
            if getattr(self.scn, "_userdata_str_map", {}).get(userdata_info) == string_value:
                if type_id is not None and hasattr(userdata_info, "hash") and userdata_info.hash != type_id:
                    userdata_info.hash = type_id
                if crc_value is not None and hasattr(userdata_info, "crc"):
                    userdata_info.crc = crc_value
                return userdata_info

        userdata_info = RSZUserDataInfo()
        if hasattr(userdata_info, "hash"):
            userdata_info.hash = int(type_id) if type_id is not None else 0
        if hasattr(userdata_info, "crc"):
            userdata_info.crc = int(crc_value) if crc_value is not None else 0
        if hasattr(userdata_info, "string_offset"):
            userdata_info.string_offset = 0
        if not hasattr(self.scn, "userdata_infos"):
            self.scn.userdata_infos = []
        self.scn.userdata_infos.append(userdata_info)
        if not hasattr(self.scn, "_userdata_str_map"):
            self.scn._userdata_str_map = {}
        self.scn._userdata_str_map[userdata_info] = string_value
        return userdata_info

    def _create_userdata_instance_for_field(
        self,
        field_type: str,
        insertion_index: int,
        userdata_string: str | None = None,
    ) -> int:
        if getattr(self.scn, "has_embedded_rsz", False):
            raise NotImplementedError(
                "Creating new default object graphs with embedded RSZ userdata is not supported yet. "
                "Use clone-based workflows for this file."
            )

        type_info, type_id = self.type_registry.find_type_by_name(field_type)
        if not type_info or not type_id:
            raise ValueError(f"Type not found for userdata field: {field_type}")

        instance_info = self._initialize_new_instance(type_id, type_info)
        self._insert_instance_and_update_references(insertion_index, instance_info)
        self.scn.parsed_elements[insertion_index] = {}
        self.scn.instance_hierarchy[insertion_index] = {"children": [], "parent": None}

        if not hasattr(self.scn, "rsz_userdata_infos"):
            self.scn.rsz_userdata_infos = []
        if not hasattr(self.scn, "_rsz_userdata_dict"):
            self.scn._rsz_userdata_dict = {}
        if not hasattr(self.scn, "_rsz_userdata_set"):
            self.scn._rsz_userdata_set = set()
        if not hasattr(self.scn, "_rsz_userdata_str_map"):
            self.scn._rsz_userdata_str_map = {}

        final_string = userdata_string if userdata_string is not None else field_type

        userdata_info = RSZUserDataInfo()
        userdata_info.instance_id = insertion_index
        if hasattr(userdata_info, "hash"):
            userdata_info.hash = type_id
        if hasattr(userdata_info, "crc"):
            userdata_info.crc = self._parse_crc_value(type_info.get("crc", 0))
        if hasattr(userdata_info, "string_offset"):
            userdata_info.string_offset = 0

        self.scn.rsz_userdata_infos.append(userdata_info)
        self.scn._rsz_userdata_dict[insertion_index] = userdata_info
        self.scn._rsz_userdata_set.add(insertion_index)
        self.scn._rsz_userdata_str_map[userdata_info] = final_string
        self._ensure_header_userdata_string(final_string, type_id, self._parse_crc_value(type_info.get("crc", 0)))

        if hasattr(self.scn, "rsz_header") and hasattr(self.scn.rsz_header, "userdata_count"):
            self.scn.rsz_header.userdata_count = len(self.scn.rsz_userdata_infos)
        if hasattr(self.scn, "header") and hasattr(self.scn.header, "userdata_count"):
            self.scn.header.userdata_count = len(getattr(self.scn, "userdata_infos", []))
        return insertion_index

    def _create_object_graph(
        self,
        type_info: dict[str, Any],
        type_id: int,
        insertion_index: int,
        parent_instance_id: int | None = None,
    ) -> dict[str, Any]:
        next_insertion_index = insertion_index
        created_instance_ids: list[int] = []

        def create_instance_for_type(current_type_info, current_type_id, visited_types: set[str] | None = None):
            nonlocal next_insertion_index

            if visited_types is None:
                visited_types = set()

            type_name = current_type_info.get("name", "")
            next_stack = set(visited_types)
            if type_name:
                next_stack.add(type_name)

            instance_fields: dict[str, Any] = {}
            self._initialize_fields_from_type_info(instance_fields, current_type_info, instance_id=next_insertion_index)

            for field_def in current_type_info.get("fields", []):
                field_name = field_def.get("name", "")
                if not field_name:
                    continue

                field_obj = instance_fields.get(field_name)
                if field_obj is None:
                    continue

                original_type = getattr(field_obj, "orig_type", "")
                if isinstance(field_obj, ObjectData) and original_type and original_type not in next_stack:
                    child_type_info, child_type_id = self.type_registry.find_type_by_name(original_type)
                    if child_type_info and child_type_id:
                        field_obj.value = create_instance_for_type(child_type_info, child_type_id, next_stack)
                elif isinstance(field_obj, UserDataData) and original_type:
                    field_obj.value = self._create_userdata_instance_for_field(original_type, next_insertion_index)
                    field_obj.string = original_type
                    next_insertion_index += 1

            new_instance = self._initialize_new_instance(current_type_id, current_type_info)
            self._insert_instance_and_update_references(next_insertion_index, new_instance)

            instance_id = next_insertion_index
            self.scn.parsed_elements[instance_id] = instance_fields
            self._rebind_array_ownership(instance_fields, instance_id)
            self.scn.instance_hierarchy[instance_id] = {"children": [], "parent": None}
            next_insertion_index += 1
            created_instance_ids.append(instance_id)

            for field_obj in instance_fields.values():
                if isinstance(field_obj, ObjectData) and field_obj.value > 0:
                    self._link_parent_child(instance_id, field_obj.value)

            return instance_id

        root_instance_id = create_instance_for_type(type_info, type_id)
        inserted_count = next_insertion_index - insertion_index
        actual_parent_instance_id = parent_instance_id
        if parent_instance_id is not None and insertion_index <= parent_instance_id:
            actual_parent_instance_id = parent_instance_id + inserted_count
        if actual_parent_instance_id is not None:
            self._link_parent_child(actual_parent_instance_id, root_instance_id)

        return {
            "root_instance_id": root_instance_id,
            "created_instance_ids": created_instance_ids,
            "inserted_count": inserted_count,
            "actual_parent_instance_id": actual_parent_instance_id,
        }

    def _insert_array_element(self, array_data: ArrayData, element: Any, element_index: int | None = None) -> int:
        if element_index is None:
            insertion_index = len(array_data.values)
        else:
            if element_index < 0 or element_index > len(array_data.values):
                raise IndexError(f"Array index out of range: {element_index}")
            insertion_index = element_index

        if insertion_index >= len(array_data.values):
            array_data.values.append(element)
        else:
            array_data.values.insert(insertion_index, element)

        if hasattr(element, "_container_array"):
            element._container_array = array_data
        if hasattr(element, "_container_index"):
            element._container_index = insertion_index
        self._refresh_array_indices(array_data)
        return insertion_index

    def append_new_object_to_array(
        self,
        parent_instance_id: int,
        field_name: str,
        type_name: str | None = None,
        *,
        element_index: int | None = None,
    ) -> dict[str, Any]:
        array_data = self.resolve_array(parent_instance_id, field_name)
        if array_data.element_class != ObjectData:
            raise TypeError(f"{parent_instance_id}.{field_name} is not an ObjectData array.")

        resolved_type_name = type_name or getattr(array_data, "orig_type", "")
        if not resolved_type_name:
            raise ValueError("Target array element type is unknown; pass --type explicitly.")

        type_info, type_id = self.type_registry.find_type_by_name(resolved_type_name)
        if not type_info or not type_id:
            raise ValueError(f"Type not found in registry: {resolved_type_name}")

        insertion_index = self._calculate_array_element_insertion_index_for_position(
            parent_instance_id,
            field_name,
            element_index,
        )
        creation = self._create_object_graph(type_info, type_id, insertion_index, parent_instance_id=parent_instance_id)
        inserted_at = self._insert_array_element(
            array_data,
            ObjectData(creation["root_instance_id"], resolved_type_name),
            element_index,
        )
        creation["array_index"] = inserted_at
        creation["type_name"] = resolved_type_name
        return creation

    def append_clone_to_object_array(
        self,
        parent_instance_id: int,
        field_name: str,
        source_instance_id: int,
        *,
        element_index: int | None = None,
    ) -> dict[str, Any]:
        array_data = self.resolve_array(parent_instance_id, field_name)
        if source_instance_id <= 0 or source_instance_id >= len(self.scn.instance_infos):
            raise ValueError(f"Invalid source_instance_id: {source_instance_id}")

        graph_ids = self._collect_all_nested_objects(source_instance_id)
        dependency_graph = self._build_dependency_graph(graph_ids)
        clone_order = RszInstanceOperations.topological_sort(dependency_graph)

        snapshot_fields = {
            instance_id: self._clone_value(self.scn.parsed_elements.get(instance_id, {}))
            for instance_id in clone_order
        }
        snapshot_instance_infos = {
            instance_id: copy.copy(self.scn.instance_infos[instance_id])
            for instance_id in clone_order
        }
        snapshot_parents: dict[int, int | None] = {}
        for instance_id in clone_order:
            references = []
            for candidate, refs in dependency_graph.items():
                if instance_id in refs:
                    references.append(candidate)
            snapshot_parents[instance_id] = references[0] if references else None

        insertion_index = self._calculate_array_element_insertion_index_for_position(
            parent_instance_id,
            field_name,
            element_index,
        )
        current_index = insertion_index
        mapping: dict[int, int] = {}

        for old_id in clone_order:
            source_info = snapshot_instance_infos[old_id]
            type_info = self.type_registry.get_type_info(source_info.type_id)
            new_instance = self._initialize_new_instance(source_info.type_id, type_info)
            self._insert_instance_and_update_references(current_index, new_instance)
            mapping[old_id] = current_index
            current_index += 1

        inserted_count = len(clone_order)
        actual_parent_instance_id = (
            parent_instance_id + inserted_count if parent_instance_id >= insertion_index else parent_instance_id
        )

        for old_id in clone_order:
            new_id = mapping[old_id]
            fields_copy = snapshot_fields[old_id]
            update_references_with_mapping(fields_copy, mapping)
            self.scn.parsed_elements[new_id] = fields_copy

        for old_id in clone_order:
            new_id = mapping[old_id]
            if old_id == source_instance_id:
                parent_id = actual_parent_instance_id
            else:
                original_parent = snapshot_parents.get(old_id)
                parent_id = mapping.get(original_parent) if original_parent is not None else None

            fields = self.scn.parsed_elements[new_id]
            children = sorted(RszInstanceOperations.find_object_references(fields) & set(mapping.values()))
            self.scn.instance_hierarchy[new_id] = {"children": children, "parent": parent_id}

        self._link_parent_child(actual_parent_instance_id, mapping[source_instance_id])

        inserted_at = self._insert_array_element(
            array_data,
            ObjectData(mapping[source_instance_id], getattr(array_data, "orig_type", "")),
            element_index,
        )

        return {
            "source_instance_id": source_instance_id,
            "new_root_instance_id": mapping[source_instance_id],
            "mapping": mapping,
            "actual_parent_instance_id": actual_parent_instance_id,
            "clone_order": clone_order,
            "array_index": inserted_at,
        }

    def _cleanup_userdata_for_instance(self, instance_id):
        rsz_indices_to_remove = []
        rsz_userdata_to_remove = []

        for index, rui in enumerate(getattr(self.scn, "rsz_userdata_infos", [])):
            if rui.instance_id == instance_id:
                rsz_indices_to_remove.append(index)
                rsz_userdata_to_remove.append(rui)

        userdata_infos_to_remove = []
        for rui in rsz_userdata_to_remove:
            rui_string = getattr(self.scn, "_rsz_userdata_str_map", {}).get(rui, "")
            string_still_in_use = False
            for other_rui in getattr(self.scn, "rsz_userdata_infos", []):
                if other_rui not in rsz_userdata_to_remove:
                    other_string = getattr(self.scn, "_rsz_userdata_str_map", {}).get(other_rui, "")
                    if other_string == rui_string:
                        string_still_in_use = True
                        break
            if not string_still_in_use:
                for ui in list(getattr(self.scn, "userdata_infos", [])):
                    ui_string = getattr(self.scn, "_userdata_str_map", {}).get(ui, "")
                    if ui_string == rui_string and ui not in userdata_infos_to_remove:
                        userdata_infos_to_remove.append(ui)
                        break

        if instance_id in getattr(self.scn, "_rsz_userdata_dict", {}):
            del self.scn._rsz_userdata_dict[instance_id]
        if instance_id in getattr(self.scn, "_rsz_userdata_set", set()):
            self.scn._rsz_userdata_set.remove(instance_id)

        for rui in rsz_userdata_to_remove:
            if rui in getattr(self.scn, "_rsz_userdata_str_map", {}):
                del self.scn._rsz_userdata_str_map[rui]

        for index in sorted(rsz_indices_to_remove, reverse=True):
            del self.scn.rsz_userdata_infos[index]

        for ui in userdata_infos_to_remove:
            if ui in getattr(self.scn, "_userdata_str_map", {}):
                del self.scn._userdata_str_map[ui]
            if ui in getattr(self.scn, "userdata_infos", []):
                self.scn.userdata_infos.remove(ui)

    def _update_userdata_references(self, deleted_ids, id_mapping):
        new_userdata_dict = {}
        for instance_id, rui in getattr(self.scn, "_rsz_userdata_dict", {}).items():
            if instance_id not in deleted_ids:
                new_id = id_mapping.get(instance_id, instance_id)
                new_userdata_dict[new_id] = rui
        self.scn._rsz_userdata_dict = new_userdata_dict

        self.scn._rsz_userdata_set = {
            id_mapping.get(instance_id, instance_id)
            for instance_id in getattr(self.scn, "_rsz_userdata_set", set())
            if instance_id not in deleted_ids
        }

        index = 0
        while index < len(getattr(self.scn, "rsz_userdata_infos", [])):
            rui = self.scn.rsz_userdata_infos[index]
            if rui.instance_id in deleted_ids:
                if rui in getattr(self.scn, "_rsz_userdata_str_map", {}):
                    del self.scn._rsz_userdata_str_map[rui]
                self.scn.rsz_userdata_infos.pop(index)
                continue
            if rui.instance_id in id_mapping:
                rui.instance_id = id_mapping[rui.instance_id]
            index += 1

        for ui in list(getattr(self.scn, "_userdata_str_map", {}).keys()):
            if ui not in getattr(self.scn, "userdata_infos", []):
                del self.scn._userdata_str_map[ui]

    def _perform_instance_deletion(self, deleted_ids: set[int]) -> dict[str, Any]:
        if not deleted_ids:
            return {"deleted_ids": [], "id_mapping": {}}

        for deleted_id in sorted(deleted_ids):
            self._cleanup_userdata_for_instance(deleted_id)

        old_count = len(self.scn.instance_infos)
        id_mapping = {}
        new_index = 0
        for old_id in range(old_count):
            if old_id in deleted_ids:
                continue
            id_mapping[old_id] = new_index
            new_index += 1

        new_instance_infos = []
        for old_id, instance_info in enumerate(self.scn.instance_infos):
            if old_id not in deleted_ids:
                new_instance_infos.append(instance_info)
        self.scn.instance_infos = new_instance_infos

        new_parsed_elements = {}
        for instance_id, fields in self.scn.parsed_elements.items():
            if instance_id in deleted_ids:
                continue
            update_references_with_mapping(fields, id_mapping, deleted_ids)
            new_fields_id = id_mapping[instance_id]
            new_parsed_elements[new_fields_id] = fields
        self.scn.parsed_elements = new_parsed_elements

        new_hierarchy = {}
        for instance_id, data in self.scn.instance_hierarchy.items():
            if instance_id in deleted_ids:
                continue
            new_id = id_mapping[instance_id]
            new_children = []
            for child_id in data["children"]:
                if child_id in deleted_ids:
                    continue
                new_children.append(id_mapping.get(child_id, child_id))
            parent_id = data["parent"]
            if parent_id in deleted_ids:
                parent_id = None
            elif parent_id is not None:
                parent_id = id_mapping.get(parent_id, parent_id)
            new_hierarchy[new_id] = {"children": new_children, "parent": parent_id}
        self.scn.instance_hierarchy = new_hierarchy

        for index, value in enumerate(self.scn.object_table):
            if value in deleted_ids:
                self.scn.object_table[index] = 0
            else:
                self.scn.object_table[index] = id_mapping.get(value, value)

        self._update_userdata_references(deleted_ids, id_mapping)

        for fields in self.scn.parsed_elements.values():
            for field_data in fields.values():
                if isinstance(field_data, ArrayData):
                    owning_id = getattr(field_data, "_owning_instance_id", None)
                    if owning_id is not None:
                        field_data._owning_instance_id = id_mapping.get(owning_id, owning_id)
                    container_parent = getattr(field_data, "_container_parent_id", None)
                    if container_parent is not None:
                        field_data._container_parent_id = id_mapping.get(container_parent, container_parent)
                    self._refresh_array_indices(field_data)

        return {
            "deleted_ids": sorted(deleted_ids),
            "id_mapping": id_mapping,
        }

    def delete_array_element(self, parent_instance_id: int, field_name: str, element_index: int) -> dict[str, Any]:
        array_data = self.resolve_array(parent_instance_id, field_name)
        if element_index < 0 or element_index >= len(array_data.values):
            raise IndexError(f"Array index out of range: {element_index}")

        element = array_data.values[element_index]
        instance_id = 0
        ref_type = None
        if isinstance(element, ObjectData) and element.value > 0:
            instance_id = element.value
            ref_type = "object"
        elif isinstance(element, UserDataData) and element.value > 0:
            instance_id = element.value
            ref_type = "userdata"

        del array_data.values[element_index]
        self._refresh_array_indices(array_data)

        if not instance_id or not ref_type:
            return {
                "removed_reference_only": True,
                "deleted_graph": False,
                "deleted_ids": [],
            }

        if ref_type == "object":
            deleted_ids = self._collect_all_nested_objects(instance_id)
        else:
            deleted_ids = {instance_id}

        external_references = {}
        for target_id in sorted(deleted_ids):
            references = RszInstanceOperations.find_all_instance_references(self.scn.parsed_elements, target_id)
            for ref_instance_id, ref_fields in references.items():
                if ref_instance_id not in deleted_ids:
                    external_references.setdefault(target_id, {})[ref_instance_id] = ref_fields

        if external_references:
            return {
                "removed_reference_only": True,
                "deleted_graph": False,
                "deleted_ids": [],
                "external_references": external_references,
            }

        result = self._perform_instance_deletion(deleted_ids)
        result["removed_reference_only"] = False
        result["deleted_graph"] = True
        result["reference_type"] = ref_type
        result["root_deleted_instance_id"] = instance_id
        return result

    def resolve_field(self, start_instance_id: int, field_path: str) -> ResolvedField:
        current_instance_id = start_instance_id
        parts = [part for part in field_path.split(".") if part]
        if not parts:
            raise ValueError("field_path must not be empty")

        for index, part in enumerate(parts):
            array_index = None
            field_name = part
            if "[" in part and part.endswith("]"):
                field_name, raw_index = part[:-1].split("[", 1)
                field_name = field_name.strip()
                if not field_name:
                    raise ValueError(f"Invalid array path segment: {part!r}")
                array_index = int(raw_index, 10)

            fields = self.scn.parsed_elements.get(current_instance_id)
            if fields is None:
                raise KeyError(f"Instance {current_instance_id} has no parsed fields.")
            if field_name not in fields:
                raise KeyError(f"Field {field_name!r} not found on instance {current_instance_id}.")
            field_obj = fields[field_name]

            if array_index is not None:
                if not isinstance(field_obj, ArrayData):
                    raise TypeError(f"Field {field_name!r} on instance {current_instance_id} is not an array.")
                if array_index < 0 or array_index >= len(field_obj.values):
                    raise IndexError(f"Array index out of range: {part!r}")
                field_obj = field_obj.values[array_index]

            is_last = index == len(parts) - 1
            if is_last:
                return ResolvedField(current_instance_id, part, field_obj)

            if isinstance(field_obj, (ObjectData, UserDataData)) and field_obj.value > 0:
                current_instance_id = field_obj.value
                continue

            raise TypeError(f"Field path segment {part!r} on instance {current_instance_id} is not a traversable reference.")

        raise RuntimeError("Unreachable")

    def _coerce_value(self, field_obj, raw_value: str):
        class_name = field_obj.__class__.__name__

        if isinstance(field_obj, BoolData):
            lowered = raw_value.strip().lower()
            if lowered in {"true", "1", "yes", "on"}:
                return True
            if lowered in {"false", "0", "no", "off"}:
                return False
            raise ValueError(f"Invalid boolean literal: {raw_value}")

        if isinstance(field_obj, (StringData, ResourceData)):
            return raw_value

        if hasattr(field_obj, "value"):
            current_value = getattr(field_obj, "value")
            if isinstance(current_value, bool):
                return raw_value.strip().lower() in {"true", "1", "yes", "on"}
            if isinstance(current_value, int):
                return int(raw_value, 0)
            if isinstance(current_value, float):
                return float(raw_value)

        raise TypeError(f"Field type {class_name} is not supported by set_scalar_field.")

    def set_scalar_field(self, start_instance_id: int, field_path: str, raw_value: str) -> dict[str, Any]:
        resolved = self.resolve_field(start_instance_id, field_path)
        field_obj = resolved.field_obj

        if hasattr(field_obj, "value"):
            new_value = self._coerce_value(field_obj, raw_value)
            old_value = getattr(field_obj, "value")
            field_obj.value = new_value
            return {
                "instance_id": resolved.instance_id,
                "field_name": resolved.field_name,
                "old_value": old_value,
                "new_value": new_value,
            }

        raise TypeError(f"Field {field_path} does not expose a simple .value slot.")
