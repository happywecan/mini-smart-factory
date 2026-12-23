Attribute VB_Name = "ShiftReport"
Option Explicit
'==============================================================================
' Mini Fab 班報：把 fab/export/shift/ 的 CSV 匯入 Excel，整理成一份可以交班的報表。
'
' 做的事（自動化原本要手工做的每班流程）：
'   1. 讓使用者選資料夾（預設 fab\export\shift）
'   2. 把 6 個 CSV 各匯入一張工作表（UTF-8，中文不會亂碼）
'   3. 依欄名套用數字格式（分鐘/小時 0.0、利用率 0.0%、時間 yyyy-mm-dd hh:mm）
'   4. 標記瓶頸站（平均排隊最長的那一列）、利用率資料橫條、逾期 lot 依逾期時數排序
'   5. 畫「各站平均排隊時間」直條圖
'   6. 產生「摘要」工作表（KPI + 產生時間），並匯出 PDF
'
' 用法：Excel 開新活頁簿 → Alt+F11 → 檔案 → 匯入檔案 → 選這個 .bas → 執行 BuildShiftReport
'       （存檔請另存成 .xlsm）
'
' 注意：這個模組寫在沒有 Excel 可執行環境的情況下，尚未在 Excel 實跑驗證。
'       第一次執行請依 vba/README.md 的檢查清單逐項確認。
'==============================================================================

Private Const SHEET_SUMMARY As String = "摘要"
Private Const SHEET_NAMES As String = "摘要|各站排隊|各站統計|機台利用率|逾期Lot|在線WIP"
Private Const COLOR_HEADER As Long = 5855577    ' RGB(89, 89, 89) 深灰
Private Const COLOR_ALERT As Long = 13421823    ' RGB(255, 204, 204) 淡紅

Public Sub BuildShiftReport()
    Dim folder As String
    folder = PickFolder()
    If Len(folder) = 0 Then Exit Sub
    BuildShiftReportFrom folder, True
End Sub

' 不跳對話框的入口（排程或測試用）：showMsg:=False 時不顯示完成訊息
Public Sub BuildShiftReportFrom(ByVal folder As String, Optional ByVal showMsg As Boolean = True)
    Dim prevCalc As Long

    On Error GoTo Fail
    Application.ScreenUpdating = False
    prevCalc = Application.Calculation
    Application.Calculation = xlCalculationManual

    ResetSheets

    ImportCsv folder, "wip_by_step.csv", "各站排隊"
    ImportCsv folder, "step_stats.csv", "各站統計"
    ImportCsv folder, "tool_util.csv", "機台利用率"
    ImportCsv folder, "late_lots.csv", "逾期Lot"
    ImportCsv folder, "wip.csv", "在線WIP"
    ImportCsv folder, "summary.csv", "摘要_raw"

    FormatSheet ThisWorkbook.Worksheets("各站排隊")
    FormatSheet ThisWorkbook.Worksheets("各站統計")
    FormatSheet ThisWorkbook.Worksheets("機台利用率")
    FormatSheet ThisWorkbook.Worksheets("逾期Lot")
    FormatSheet ThisWorkbook.Worksheets("在線WIP")

    HighlightBottleneck ThisWorkbook.Worksheets("各站統計")
    AddUtilizationBars ThisWorkbook.Worksheets("機台利用率")
    AddQueueChart ThisWorkbook.Worksheets("各站統計")
    BuildSummary ThisWorkbook.Worksheets("摘要_raw")

    Application.Calculation = prevCalc
    Application.ScreenUpdating = True

    ExportPdf folder
    ThisWorkbook.Worksheets(SHEET_SUMMARY).Activate
    If showMsg Then MsgBox "班報完成。PDF 已存到：" & vbCrLf & folder, vbInformation, "Mini Fab 班報"
    Exit Sub

Fail:
    Application.Calculation = xlCalculationAutomatic
    Application.ScreenUpdating = True
    If showMsg Then MsgBox "班報失敗：" & Err.Description & " (" & Err.Number & ")", vbCritical, "Mini Fab 班報" Else Err.Raise Err.Number, , Err.Description
End Sub

'------------------------------------------------------------------ 選資料夾
Private Function PickFolder() As String
    Dim dlg As Object
    Set dlg = Application.FileDialog(4)          ' msoFileDialogFolderPicker
    dlg.Title = "選擇 CSV 所在資料夾（fab\export\shift）"
    If dlg.Show = -1 Then PickFolder = dlg.SelectedItems(1) Else PickFolder = ""
End Function

'------------------------------------------------------------------ 工作表管理
Private Sub ResetSheets()
    Dim names() As String
    Dim i As Long
    Dim ws As Worksheet
    Dim tmp As Worksheet

    ' Excel 不允許刪光所有工作表，所以先加一張暫存表墊著
    Set tmp = ThisWorkbook.Worksheets.Add(After:=ThisWorkbook.Worksheets(ThisWorkbook.Worksheets.Count))
    tmp.Name = "_tmp"

    Application.DisplayAlerts = False
    names = Split(SHEET_NAMES & "|摘要_raw", "|")
    For i = LBound(names) To UBound(names)
        If SheetExists(names(i)) Then ThisWorkbook.Worksheets(names(i)).Delete
    Next i
    ' 活頁簿原本的預設空白工作表（Sheet1 / 工作表1）也不需要
    For i = ThisWorkbook.Worksheets.Count To 1 Step -1
        Set ws = ThisWorkbook.Worksheets(i)
        If ws.Name <> "_tmp" And (Left$(ws.Name, 5) = "Sheet" Or Left$(ws.Name, 3) = "工作表") Then ws.Delete
    Next i
    Application.DisplayAlerts = True

    For i = LBound(names) To UBound(names)
        Set ws = ThisWorkbook.Worksheets.Add(After:=ThisWorkbook.Worksheets(ThisWorkbook.Worksheets.Count))
        ws.Name = names(i)
    Next i

    Application.DisplayAlerts = False
    tmp.Delete
    Application.DisplayAlerts = True
End Sub

Private Function SheetExists(ByVal nm As String) As Boolean
    Dim ws As Worksheet
    For Each ws In ThisWorkbook.Worksheets
        If ws.Name = nm Then SheetExists = True: Exit Function
    Next ws
End Function

'------------------------------------------------------------------ 匯入 CSV
Private Sub ImportCsv(ByVal folder As String, ByVal fileName As String, ByVal sheetName As String)
    Dim path As String
    Dim ws As Worksheet
    Dim qt As QueryTable

    path = folder & Application.PathSeparator & fileName
    If Dir(path) = "" Then Err.Raise vbObjectError + 1, , "找不到檔案：" & path

    Set ws = ThisWorkbook.Worksheets(sheetName)
    Set qt = ws.QueryTables.Add(Connection:="TEXT;" & path, Destination:=ws.Range("A1"))
    With qt
        .TextFilePlatform = 65001                ' UTF-8
        .TextFileParseType = xlDelimited
        .TextFileCommaDelimiter = True
        .TextFileTextQualifier = xlTextQualifierDoubleQuote
        .AdjustColumnWidth = False
        .RefreshStyle = xlOverwriteCells
        .Refresh BackgroundQuery:=False
    End With
    qt.Delete                                    ' 只留值，不留外部連結（交班檔不應依賴路徑）
End Sub

'------------------------------------------------------------------ 格式
Private Sub FormatSheet(ByVal ws As Worksheet)
    Dim lastCol As Long, lastRow As Long, c As Long
    Dim h As String

    lastCol = ws.Cells(1, ws.Columns.Count).End(xlToLeft).Column
    lastRow = ws.Cells(ws.Rows.Count, 1).End(xlUp).Row

    With ws.Range(ws.Cells(1, 1), ws.Cells(1, lastCol))
        .Font.Bold = True
        .Font.Color = RGB(255, 255, 255)
        .Interior.Color = COLOR_HEADER
    End With

    For c = 1 To lastCol
        h = LCase$(CStr(ws.Cells(1, c).Value))
        If lastRow >= 2 Then
            With ws.Range(ws.Cells(2, c), ws.Cells(lastRow, c))
                If h = "availability" Or h = "utilization" Then
                    .NumberFormat = "0.0%"
                ElseIf Right$(h, 4) = "_min" Or Right$(h, 6) = "_hours" Or h = "hours_late" Then
                    .NumberFormat = "0.0"
                ElseIf Right$(h, 3) = "_ts" Then
                    .NumberFormat = "yyyy-mm-dd hh:mm"
                End If
            End With
        End If
    Next c

    ws.Cells.EntireColumn.AutoFit
    ws.Activate
    ActiveWindow.FreezePanes = False
    ws.Range("A2").Select
    ActiveWindow.FreezePanes = True
End Sub

'------------------------------------------------------------------ 瓶頸站：平均排隊最長的那一列標紅
Private Sub HighlightBottleneck(ByVal ws As Worksheet)
    Dim lastRow As Long, qCol As Long, c As Long, r As Long, bestRow As Long
    Dim best As Double

    lastRow = ws.Cells(ws.Rows.Count, 1).End(xlUp).Row
    For c = 1 To ws.Cells(1, ws.Columns.Count).End(xlToLeft).Column
        If ws.Cells(1, c).Value = "avg_queue_min" Then qCol = c
    Next c
    If qCol = 0 Or lastRow < 2 Then Exit Sub

    best = -1
    For r = 2 To lastRow
        If ws.Cells(r, qCol).Value > best Then best = ws.Cells(r, qCol).Value: bestRow = r
    Next r
    ws.Range(ws.Cells(bestRow, 1), ws.Cells(bestRow, ws.Cells(1, ws.Columns.Count).End(xlToLeft).Column)).Interior.Color = COLOR_ALERT
    ws.Cells(bestRow, 1).Offset(0, ws.Cells(1, ws.Columns.Count).End(xlToLeft).Column).Value = "<- 瓶頸"
End Sub

'------------------------------------------------------------------ 利用率資料橫條
Private Sub AddUtilizationBars(ByVal ws As Worksheet)
    Dim lastRow As Long, c As Long, uCol As Long
    lastRow = ws.Cells(ws.Rows.Count, 1).End(xlUp).Row
    For c = 1 To ws.Cells(1, ws.Columns.Count).End(xlToLeft).Column
        If ws.Cells(1, c).Value = "utilization" Then uCol = c
    Next c
    If uCol = 0 Or lastRow < 2 Then Exit Sub
    ws.Range(ws.Cells(2, uCol), ws.Cells(lastRow, uCol)).FormatConditions.AddDatabar
End Sub

'------------------------------------------------------------------ 圖表：各站平均排隊時間
Private Sub AddQueueChart(ByVal ws As Worksheet)
    Dim lastRow As Long, qCol As Long, c As Long
    Dim co As ChartObject
    Dim anchor As Range

    lastRow = ws.Cells(ws.Rows.Count, 1).End(xlUp).Row
    For c = 1 To ws.Cells(1, ws.Columns.Count).End(xlToLeft).Column
        If ws.Cells(1, c).Value = "avg_queue_min" Then qCol = c
    Next c
    If qCol = 0 Or lastRow < 2 Then Exit Sub

    Set anchor = ws.Cells(lastRow + 3, 1)
    Set co = ws.ChartObjects.Add(anchor.Left, anchor.Top, 460, 260)
    With co.Chart
        .ChartType = xlColumnClustered
        .SetSourceData Source:=Union(ws.Range(ws.Cells(1, 2), ws.Cells(lastRow, 2)), _
                                     ws.Range(ws.Cells(1, qCol), ws.Cells(lastRow, qCol)))
        .HasTitle = True
        .ChartTitle.Text = "各站平均排隊時間（分鐘）"
        .HasLegend = False
    End With
End Sub

'------------------------------------------------------------------ 摘要頁
Private Sub BuildSummary(ByVal raw As Worksheet)
    Dim ws As Worksheet
    Dim r As Long, outRow As Long, lastRow As Long
    Dim kind As String, v As Variant

    Set ws = ThisWorkbook.Worksheets(SHEET_SUMMARY)
    ws.Range("A1").Value = "Mini Fab 班報"
    ws.Range("A1").Font.Size = 18
    ws.Range("A1").Font.Bold = True
    ws.Range("A2").Value = "產生時間：" & Format$(Now, "yyyy-mm-dd hh:nn") & "（資料時間為 UTC）"
    ws.Range("A2").Font.Italic = True

    ws.Range("A4").Value = "指標"
    ws.Range("B4").Value = "數值"
    With ws.Range("A4:B4")
        .Font.Bold = True
        .Font.Color = RGB(255, 255, 255)
        .Interior.Color = COLOR_HEADER
    End With

    lastRow = raw.Cells(raw.Rows.Count, 1).End(xlUp).Row
    outRow = 5
    For r = 2 To lastRow
        kind = CStr(raw.Cells(r, 3).Value)
        v = raw.Cells(r, 2).Value
        ws.Cells(outRow, 1).Value = raw.Cells(r, 1).Value
        ws.Cells(outRow, 2).Value = v
        Select Case kind
            Case "pct": ws.Cells(outRow, 2).NumberFormat = "0.0%"
            Case "hours", "minutes": ws.Cells(outRow, 2).NumberFormat = "0.0"
            Case "int": ws.Cells(outRow, 2).NumberFormat = "#,##0"
        End Select
        ws.Cells(outRow, 2).HorizontalAlignment = xlRight
        outRow = outRow + 1
    Next r

    Application.DisplayAlerts = False
    raw.Delete
    Application.DisplayAlerts = True
    ws.Columns("A:B").AutoFit
End Sub

'------------------------------------------------------------------ 匯出 PDF
Private Sub ExportPdf(ByVal folder As String)
    Dim target As String
    target = folder & Application.PathSeparator & "shift_report_" & Format$(Now, "yyyymmdd_hhnn") & ".pdf"
    ThisWorkbook.ExportAsFixedFormat Type:=xlTypePDF, Filename:=target, Quality:=xlQualityStandard
End Sub
