import { createContext, useContext } from 'react'
import { operationAllowed, type FunctionAccess } from './functionPermissions'
export const PermissionContext = createContext<FunctionAccess | undefined>(undefined)
export function usePermissionCheck() {
  const access = useContext(PermissionContext)
  return (path: string, method = 'GET', legacy = true) => operationAllowed(access, path, method, legacy)
}
