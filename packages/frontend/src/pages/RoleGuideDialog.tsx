/**
 * "Compare roles" (authz): what each fixed role may do, as one table.
 *
 * Read-only. The rows come from `GET /api/authz/roles`, which is built from the
 * server's own catalogue and role table, so this never drifts from what the
 * routes enforce. Permissions are grouped by their catalogue `area`, in
 * catalogue order; each role column shows a check where the role holds it.
 */
import { useQuery } from '@tanstack/react-query';
import { Check } from 'lucide-react';
import { Fragment, useMemo } from 'react';

import { Modal, Notice, Table, TableFrame, TableSkeleton, Td, Th, Tr } from '../components/ui';
import { ROLE_LABELS, listRolePermissions, type RolePermission } from '../lib/api/workspace';

/** Catalogue order is kept: areas appear where their first permission does. */
function byArea(permissions: RolePermission[]): [string, RolePermission[]][] {
  const groups = new Map<string, RolePermission[]>();
  for (const permission of permissions) {
    const group = groups.get(permission.area);
    if (group) group.push(permission);
    else groups.set(permission.area, [permission]);
  }
  return [...groups];
}

export function RoleGuideDialog({ isOpen, onClose }: { isOpen: boolean; onClose: () => void }) {
  const query = useQuery({
    queryKey: ['authz-roles'],
    queryFn: listRolePermissions,
    enabled: isOpen,
    staleTime: Infinity,
  });
  const roles = query.data?.roles ?? [];
  const groups = useMemo(() => byArea(query.data?.permissions ?? []), [query.data]);

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="Compare roles"
      description="What each role lets a member do in this workspace. Each role includes everything the role to its left can do."
      maxWidth={760}
    >
      {query.isLoading && <TableSkeleton rows={8} columns={5} />}
      {query.isError && (
        <Notice tone="error" title="Couldn’t load the roles">
          Close this and try again.
        </Notice>
      )}
      {query.data && (
        <TableFrame label="Permissions by role">
          <Table>
            <thead>
              <tr>
                <Th>Permission</Th>
                {roles.map((role) => (
                  <Th key={role} className="text-center">
                    {ROLE_LABELS[role]}
                  </Th>
                ))}
              </tr>
            </thead>
            <tbody>
              {groups.map(([area, permissions]) => (
                <Fragment key={area}>
                  <Tr>
                    <Td colSpan={roles.length + 1} className="bg-nested py-2 text-xs font-semibold text-ink-2">
                      {area}
                    </Td>
                  </Tr>
                  {permissions.map((permission) => (
                    <Tr key={permission.name}>
                      <Td>
                        <div className="text-ink">{permission.description}</div>
                        <div className="mt-0.5 font-mono text-xs text-ink-3">{permission.name}</div>
                      </Td>
                      {roles.map((role) => {
                        const held = permission.roles.includes(role);
                        return (
                          <Td key={role} className="text-center">
                            {held ? (
                              <Check aria-label="Yes" className="mx-auto h-4 w-4 text-brand" />
                            ) : (
                              <span className="sr-only">No</span>
                            )}
                          </Td>
                        );
                      })}
                    </Tr>
                  ))}
                </Fragment>
              ))}
            </tbody>
          </Table>
        </TableFrame>
      )}
    </Modal>
  );
}
