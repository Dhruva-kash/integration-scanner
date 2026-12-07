# Teamcenter 2406 Integration Inventory

Dec 2, 2026 · PLM Nordic

> Exported from the [live report](https://claude.ai/artifact/FwyKUUVeRX4WPYtwCXt1K8) on 2026-12-07. The live report
> also has an interactive architecture diagram, which is not part of this copy.

No SAP, ERP or CAD connector is active on the DHRUVA Teamcenter 2406 environment, and a live read of the database found no SAP or ERP configuration either. Integration runs through 11 platform connectors, 120 transfer modes, the search indexer and 7 microservices.

## Integration architecture

*(Interactive diagram in the live report: integration architecture, 4 layers, 10 components.)*

Every integration path stays inside Teamcenter: clients reach the server through the web tier, and the indexer feeds Solr. The dashed box marks the SAP, ERP and CAD connections that do not exist.

## At a glance

Counts cover what is deployed or loaded, not files that only ship with Teamcenter.

| Category | Active count | What is counted |
| --- | --- | --- |
| Integration connectors | 11 | SAP 0, ERP 0, CAD 0, other platform connectors 11 |
| Mapping configurations | 19 | 16 transfer-mode files loaded into the database, 3 indexer-generated Solr mappings |
| Pipeline definitions | 58 | 51 search-indexer flows, 7 microservices |
| Scheduled sync jobs | 4 | Enabled indexer sync schedules (6 defined) |
| Third-party Teamcenter add-ons | 2 | SmartPort desktop app and its Chrome extension |
| Platform prerequisites | 13 | Java, Tomcat, databases, database drivers, Solr |

## Integration connectors

No SAP, ERP or CAD connector is deployed. ERP and CAD sample files ship in TC\_DATA but were never loaded, and no CAD application is installed on the server.

| Area | Active | Evidence | Dormant artifacts in TC\_DATA |
| --- | --- | --- | --- |
| SAP | 0 | No SAP, T4S or T4x feature in Deployment Center; no SAP software or gateway service | None |
| ERP | 0 | No ERP connector feature deployed | 13: Send-to-ERP transfer mode and transform, 7 Oracle Manufacturing files, 2 Oracle Manufacturing scripts, IntoSite mapping, IMDS integration folder |
| CAD | 0 | No NX Manager, Solid Edge, SOLIDWORKS, Creo, CATIA or Inventor integration feature or rich-client plugin | 8: CAD attribute map, NX Manager exports, 4 NX dataset definitions, 2 NX CAE data maps |
| Other | 11 | Deployment Center features and rich-client plugins | None |

The 11 other active connectors:

| Connector | Type | Basis |
| --- | --- | --- |
| PLM XML Export and Import | Data exchange | Deployment Center feature |
| TC XML Import and Export | Data exchange | Deployment Center feature |
| Classification Interface | Data exchange | Deployment Center feature |
| Active Workspace Gateway | API gateway | Deployment Center feature |
| Teamcenter GraphQL Service | API | Deployment Center feature |
| Microservice Web Tier Support | API | Deployment Center feature |
| Teamcenter Client Communication System | File transport | Deployment Center feature |
| Indexer | Search sync | Deployment Center feature |
| Microsoft Office launcher | Office | Rich-client plugin |
| Requirements Office integration | Office | Rich-client plugin |
| Siemens PLM license server | Licensing | Environment variable |

## Mapping configurations

16 transfer-mode files were loaded into the database, holding 51 transfer modes, 276 closure rules and 25 property sets. All are standard Siemens content; no customer-written mapping was found.

| File loaded into the database | Transfer modes | Closure rules | Property sets |
| --- | --- | --- | --- |
| defaultTcxmlScopeRules.xml | 18 | 16 | 13 |
| defaultTransfermodes.xml | 16 | 16 | 7 |
| siteConsolidationInternalClosureRules.xml | 0 | 167 | 0 |
| adminDataFastTraversalInternalClosureRules.xml | 0 | 38 | 0 |
| internalclosurerules.xml | 0 | 27 | 0 |
| caeCompositeViewTransferOptionSet.xml | 2 | 1 | 1 |
| caeTargetReferenceViewTransferOptionSet.xml | 2 | 1 | 1 |
| taskinboxMultiSiteTcxmlScopeRules.xml | 2 | 1 | 1 |
| TOS\_um\_managed\_JT.xml | 2 | 1 | 1 |
| TOS\_um\_managed\_NX.xml | 2 | 1 | 1 |
| PLMXML2TCXMLDefault\_TM.xml | 2 | 1 | 0 |
| siteConsolidationTransferModes.xml | 2 | 1 | 0 |
| caeBomCompareScopeRules.xml | 0 | 2 | 0 |
| caeExportXMLScopeRules.xml | 1 | 1 | 0 |
| siteConsolidationLWTransferModes.xml | 1 | 1 | 0 |
| workflowTcxmlScopeRules.xml | 1 | 1 | 0 |

Also active: 3 Solr mapping files the indexer regenerated on 2026-05-26 (TcToSolr.xslt, TcSDToSolr.xslt, TcACEToSolr.xslt).

Not counted as active: 10 transfer-mode and alias files that ship with Teamcenter but were never loaded (including NGPTransferModes.xml and tc\_oramfg\_transfermodes.xml), 28 shipped XSLT transforms and 23 attribute or alias mapping files.

## Pipeline definitions

The search indexer defines 51 flows across 7 indexing types, and 7 microservices are deployed. No Dispatcher translation pipeline is active: the indexer is configured as a Dispatcher client, but no Dispatcher server is installed.

| Indexing type | Flows | Main public flows |
| --- | --- | --- |
| objdata | 14 | index, sync, recover, savedquery, build\_suggester, clsdescriptors |
| structure | 11 | sync, syncone, export, update, readytoindex, processMMV |
| discovery | 9 | index, sync, create\_sd\_index, clear |
| multisite | 6 | index, sync, indexuids, recover |
| admin | 4 | cloneready, clonevalidate, clonecomplete, status |
| filecontent | 4 | standard, custom, show |
| fourgd | 3 | syncone, resetall |

Microservices: darsi, eureka, file-repo, gateway, microserviceparameterstore, service\_dispatcher, tcgql.

9 of the 154 workflow handler definitions do export, import or sync work: AI-export-AH, AI-process-export, AI-process-import, BC-perform-export, PIE-export-to-plmxmlfile, SCHMGT-sync-schedule-attachments, TCRS-bom-plmxml-export, TCRS-export-signoff-data and TCRS-export-to-tcxmlfile. The live database scan found that no workflow template uses any of them.

## Scheduled sync jobs

The only scheduled data sync is the search indexer, which runs inside the Teamcenter Global Search Indexing Service. 4 of its 6 schedules are enabled. There are no Teamcenter-related Windows scheduled tasks or SQL Agent jobs, and the Oracle job scheduler service is disabled.

| Time window | Object data sync | Structure sync |
| --- | --- | --- |
| Working hours | Every 600 s | Every 600 s |
| After hours | Off | Off |
| After hours 2 | Every 3,600 s | Every 3,600 s |

The time-window boundaries are not set in TimeRanges.properties, so they use the product defaults. The single SQL Agent job (syspolicy\_purge\_history) is SQL Server housekeeping, not a Teamcenter job.

## Third-party add-ons

SmartPort 25.11.11 from PLM Nordic is the only third-party Teamcenter add-on. It is a desktop app plus a Chrome extension for Active Workspace, and it raises tickets by email and ServiceNow. Its product rules point to Teamcenter RC142, NX2212 and Solid Edge 2022 folders under C:\\Siemens, none of which exist on this server.

Platform prerequisites are listed separately and not counted as add-ons:

| Category | Installed | Version |
| --- | --- | --- |
| Java runtime | JDK 17 (JAVA\_HOME) | 17.0.3 |
| Java runtime | Amazon Corretto | 11.0.8 |
| Java runtime | Java 8 Update 391 | 8.0.391 |
| Web container | Apache Tomcat (Tomcat09, running) | 9.0.65 |
| Web container | Apache Tomcat (Tomcat9, Tomcat\_9) | 9.0.52 |
| Database | Oracle Database (OracleServiceTC) | 19.3 |
| Database | Microsoft SQL Server 2019 (TCENG) | 15.0 |
| Database drivers | ODBC 13 and 17, OLE DB 18, SQL Server 2012 Native Client | Various |
| Search engine | Apache Solr (bundled with Teamcenter) | 8.11.1 |

The server also has 6 older Teamcenter 14 installs registered, which were not scanned.

## Live database findings

On 2026-12-03 a read-only live pass logged in to Teamcenter and read configuration that is stored only in the database. A second run the same day also used business-object queries and read all five database areas in full in 14.7 seconds, with every request succeeding. The results confirm the file scan: the database has no SAP or ERP integration configured either.

| Area | Count | Notes |
| --- | --- | --- |
| Integration-related preferences | 307 of 4,538 | 6 custom, 44 changed from the Siemens defaults |
| Transfer modes | 120 | 98 export, 22 import. The loaded files listed under Mapping configurations hold 51. |
| Closure rules | 437 | The loaded files hold 276 |
| Workflow process templates | 30 | 21 Online, 8 Obsolete, 1 Offline |
| Integration-related saved queries | 6 of 192 | Transfer-mode, proxy and licence-export queries |
| Property sets | 76 | All standard Siemens (TIE export, Multi-Site, PLM XML, reporting). The loaded files hold 25. |
| Transfer option sets | 53 | TIE, Multi-Site, site consolidation, Excel import and export, bulk extract |
| Workflow handler instances | 291 | 1 does integration work: TcIF-Workflow-Notifier |
| Dispatcher requests | 0 | Consistent with no Dispatcher server being installed |

### Preferences by area

| Area | Preferences | Custom | Changed from default |
| --- | --- | --- | --- |
| Data exchange | 148 | 1 | 10 |
| Messaging and notification | 52 | 2 | 9 |
| CAD | 35 | 0 | 0 |
| Generic integration | 31 | 2 | 4 |
| Search indexing | 24 | 1 | 20 |
| Office | 7 | 0 | 0 |
| API gateway and microservices | 5 | 0 | 1 |
| ERP | 4 | 0 | 0 |
| Dispatcher translation | 1 | 0 | 0 |
| SAP | 0 | 0 | 0 |

The 4 ERP preferences (ERP\_default\_bomview\_type, ERP\_Data\_relation\_primary, ERP\_register\_wso\_effective\_date\_prop and TC\_ERP\_dataset\_types\_to\_transfer) and all 35 CAD preferences are at their default values, so nobody has set them up.

The 6 custom preferences are AWC\_PDX\_export\_supported\_types, CLS\_auto\_sync\_node\_hierarchy, CLS\_auto\_sync\_search\_index\_views, AWC\_EmailRevision.SUMMARYRENDERING, AWC\_Email.CREATERENDERING and AWS\_FullTextSearch\_FacetFilters2\_ObjectData.

Most changes are in search indexing: 20 of its 24 preferences differ from the default, including the Solr URL, the Solr site ID and the batch-sync settings. The Briefcase export types and the mail server settings were also changed.

### Data-exchange transfer modes

23 of the 120 transfer modes move data between systems. None of them names SAP or ERP, and the Send-to-ERP mode that ships in TC\_DATA is not in the database.

| Family | Modes | Examples |
| --- | --- | --- |
| TIE (TC XML) | 14 | TIEExportDefaultTM, TIEImportDefault, TIEUnmanagedExportForNX\_TM, TIEUnmanagedExportForJT\_TM |
| Multi-Site | 3 | MultiSiteDefaultTM, MultiSiteDefaultTMImport, MultiSiteGlborgMode |
| Site consolidation | 3 | SiteConsolidationDefaultTM, SiteConsolidationDefaultTMImport, SiteConsolidationLWTM |
| PLM XML | 2 | PLMXML2TCXMLDefault\_TM, PLMXMLAdminDataExport |
| NX | 1 | NX\_AI\_ConfiguredDataExport\_nd |

### Workflow templates

Three of the 30 templates relate to integration. The two Briefcase export templates (Mfg Add Study For Briefcase Export and Mfg Remove Study From Briefcase Export) are Online. Integration Framework Notification Process is Obsolete, so it can no longer start new processes.

9 templates are not Online. Apart from the Integration Framework template they are leftovers that could be removed:

| Template | Copies | Stage |
| --- | --- | --- |
| Integration Framework Notification Process | 1 | Obsolete |
| New Process 1 | 5 | Obsolete |
| New Process 1 | 1 | Offline |
| CCL | 2 | Obsolete |

A template named test is Online and also looks like a draft.

The 30 templates hold 291 workflow handler instances of 40 handler types. Only one does integration work: TcIF-Workflow-Notifier, used once, almost certainly in the Obsolete Integration Framework Notification Process. None of the 9 export, import and sync handlers listed under Pipeline definitions is used in any template.

### Saved queries

The 6 integration-related saved queries are \_\_TransferMode\_Export\_Objects, \_\_TransferMode\_Import\_Objects, Proxies - Exported to Tc App, Proxies - Imported from Tc App, Audit - License Export Logs and Audit - License Export Sponsored Authentication Logs.

### Owners and change dates

The live run at 15:15 also read who owns each object and when it last changed. Every object that has an owner belongs to `infodba`, and every change was made by `infodba`. The earliest dates are all 2026-04-17, which matches when Teamcenter was installed, so anything dated later was added or changed afterwards.

| Object type | Owner and dates read | Changed after 2026-04-17 |
| --- | --- | --- |
| Transfer modes | 120 of 120 | 5 |
| Transfer option sets | 53 of 53 | 3 |
| Closure rules | last-saved date on 22 of 437 | 3 |
| Property sets | last-saved date on 38 of 76 | 3 |
| Workflow templates | 30 of 30 | 11 |

Closure rules and property sets have no owner in Teamcenter, only a last-saved date, and most of them have no date stored at all.

Most of the later changes come in matching sets of transfer mode, closure rule, property set and option set, all dated 2026-05-26 between 14:32 and 14:34: one set each for Smart Discovery, the full-text indexer and the Active Workspace (Awb0) TC XML export. That pattern looks like a template or feature being loaded that day rather than hand-made changes. Two more transfer modes, MultiSiteDefaultTM and TIEExportDefaultTM, were changed on 2026-10-06.

Of the workflow templates, 11 were created or changed after installation. They include Integration Framework Notification Process (2026-05-06), which is the likely home of the one integration handler in use, TcIF-Workflow-Notifier, as well as several versions of CCL, New Process 1 and one called test (2026-09-29).

### Scan timing

The scanner now times three things separately: how long the person takes to sign in, how long Teamcenter takes to accept the login, and how long the queries take. The 2026-12-04 12:26 run on DHRUVA shows that most of the database time is the login itself, not the reading:

| Part of the run | Time |
| --- | --- |
| Waiting for the person to sign in | 14.7 s |
| Teamcenter accepting the login | 11.1 s |
| Reading all five database areas | 10.0 s |
| Whole run | 35.9 s |

The dashboard shows the same split in its finish banner:

![Scan-complete banner: database read in 21.1 s (Teamcenter login 11.1 s, queries 10 s), sign-in took 14.7 s](images/timing_banner.png)

The Tomcat access log on DHRUVA matches this to the second: the login request finished at 12:26:14, 11 s after the sign-in was submitted, and the queries ran from then until the logout at 12:26:24. An earlier run at 11:36 showed the same pattern, with about 13 s of login inside a 21.9 s database read.

An 11 to 13 s login most likely means the pool manager is starting or assigning a Teamcenter server process for each new session. The scanner cannot shorten this. If faster logins matter for the scanner or for users, check the pool manager's warm-server settings on DHRUVA. The queries themselves are fast: the largest, the 1.5 MB preference read, finishes within a second.

## The scan dashboard

The scanner opens a local dashboard in the browser for sign-in, progress and results. It runs only on this computer (127.0.0.1) behind a one-time link, and the password goes only to the Teamcenter login and is never saved. Every number, chart bar and finding opens the list behind it. The screenshots are from the live run on 2026-12-03 at 15:15.

### Sign-in

The scan checks the installation and the web tier first, then waits for you to sign in, while the progress list on the right follows each step. The password field has a show/hide button and warns when Caps Lock is on. A wrong password gives a plain message, such as "Wrong user name or password. 2 tries left.", and you get three tries. If the scanner stops partway, the step it was on turns red and the page says to check the command window and run the scan again.

![Sign-in screen with the show-password button and the progress list](images/sign_in.png)

### Overview and key findings

The overview opens with a **Key findings** box: the few conclusions worth reading first, each with a link to its list. The first headline number now counts SAP, ERP and CAD connectors (0), with the 11 general-purpose connectors noted underneath. Below it, **Changes** compares this run with the previous one, list by list, and shows what was added, removed or changed. It reads the previous run from `integration_inventory.previous.json`, which the scanner keeps before it overwrites the inventory.

![Overview with key findings, headline numbers and changes since the previous run](images/overview.png)

### Database counts and breakdown

The 11 counts read live from Teamcenter, and charts for preferences by area, how they are set, workflow templates by stage and transfer modes by direction.

![Database counts read live from Teamcenter](images/database_counts.png)

![Breakdown charts](images/breakdown.png)

### Lists

Clicking a number opens its list over the page. Each list has:

- a filter box and sortable columns, which also work from the keyboard (Tab to a header, Enter to sort);
- **Copy** (pastes into Excel), **CSV** and **Print**, all for the rows currently shown;
- row details: click a preference to see every stored value and who set it, or a transfer mode to see its context string, who last changed it and when it was created;
- **Owner** and **Last changed** columns for transfer modes, transfer option sets and workflow templates, and **Last saved** for closure rules and property sets, which have no owner in Teamcenter;
- a link in the address bar, so the browser's Back button closes the list.

A **Search all lists** box in the top bar searches every list at once.

![Transfer-mode list with owner and last-changed columns and one row's details open](images/list_details.png)

### Saving and reopening

**Save as PDF** prints the whole report in light colours without the menus; with a list open it prints just that list. The dashboard stays open for 30 minutes after a scan, so a page refresh keeps the results. Any saved inventory can be reopened later without signing in:

```
python scan_integrations.py --view
```

The dashboard follows the computer's light or dark setting, and the button at the top right switches it.

![Overview in dark mode](images/dark_mode.png)

## Get the scanner

**Download:** TC_Integration_Scanner.zip (48 KB), attached to the [live report](https://claude.ai/artifact/FwyKUUVeRX4WPYtwCXt1K8), or from GitHub: [dist/TC_Integration_Scanner.zip](https://github.com/Dhruva-kash/teamcenter-integration-scanner/blob/main/dist/TC_Integration_Scanner.zip). On GitHub, open the file and click the download button; only people with access to the private repository can open it.

The zip holds the scanner, the dashboard and two launchers. It contains no scan results, so it describes no environment.

1. Unzip it on the Teamcenter server.
2. Double-click **Run Integration Scan.bat**. The dashboard opens in the browser.
3. Sign in with your own Teamcenter user. The password goes only to the Teamcenter login and is never saved.
4. The results appear in the dashboard and are saved as `integration_inventory.json` in the same folder.

To look at the last result again without signing in, double-click **Open Last Result.bat**. The scanner needs Windows and Python 3.9 or newer, and nothing else; `README.txt` in the zip explains how to point it at a Teamcenter installed outside `C:\SIEMENSOG\tc2406`.

**Source code:** [github.com/Dhruva-kash/integration-scanner](https://github.com/Dhruva-kash/integration-scanner), with a copy in [github.com/Dhruva-kash/teamcenter-integration-scanner](https://github.com/Dhruva-kash/teamcenter-integration-scanner). Both repositories are private, so only people given access can open them. They hold the scanner, the dashboard, the tests and the launchers, but no scan results, env files or email addresses.

## Not covered yet

This inventory comes from the installation files, Windows services, the registry, scheduled tasks, SQL Agent and two read-only live passes against the database. All five database areas have now been read.

- [x] Read the four remaining database areas by running `python scan_integrations.py --live --live-bo-queries` outside working hours
- [ ] Query Oracle scheduler jobs (needs database credentials)
- [ ] Decide whether to scan the 6 older Teamcenter 14 installs
- [ ] Correct the SmartPort product-rule paths, or confirm they target another machine
