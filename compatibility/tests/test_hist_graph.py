import unittest
from compatibility.history.hist_graph import Graph,GraphError,digest,merge_row


def node(number,parents=(),lineage='a'*32,operations=None):
    return dict(revision=f'{number:032x}',lineage=lineage,parents=[f'{p:032x}' for p in parents],operations=operations or [])


class HistGraphTests(unittest.TestCase):
    def add(self,graph,number,parents=(),**kwargs):
        document=node(number,parents,**kwargs);graph.add(document,digest(document));return document['revision']

    def test_immutable_duplicate_and_content_collision(self):
        graph=Graph();document=node(1)
        self.assertTrue(graph.add(document,digest(document)))
        self.assertFalse(graph.add(document,digest(document)))
        changed={**document,'actor':'different'}
        with self.assertRaisesRegex(GraphError,'620061'):graph.add(changed,digest(changed))

    def test_digest_parent_lineage_and_budget_validation(self):
        with self.assertRaisesRegex(GraphError,'620060'):Graph().add(node(1),'0'*64)
        with self.assertRaisesRegex(GraphError,'620062'):self.add(Graph(),2,(1,))
        graph=Graph(node_limit=1);self.add(graph,1)
        with self.assertRaisesRegex(GraphError,'620065'):self.add(graph,2,(1,))
        graph=Graph();self.add(graph,1)
        with self.assertRaisesRegex(GraphError,'620063'):self.add(graph,2,(1,),lineage='b'*32)

    def test_common_ancestor_requires_proven_lineage(self):
        graph=Graph();base=self.add(graph,1);target=self.add(graph,2,(1,));source=self.add(graph,3,(1,))
        self.assertEqual(graph.merge_base(target,source),base)
        unrelated=self.add(graph,4,lineage='b'*32)
        with self.assertRaisesRegex(GraphError,'620063'):graph.merge_base(target,unrelated)

    def test_criss_cross_merge_bases_are_not_guessed(self):
        graph=Graph()
        for n,p in [(1,()),(2,(1,)),(3,(1,)),(4,(2,3)),(5,(3,2))]:self.add(graph,n,p)
        with self.assertRaisesRegex(GraphError,'620064'):graph.merge_base(f'{4:032x}',f'{5:032x}')

    def test_operation_token_different_payload_is_not_retry(self):
        graph=Graph();operation=dict(operation_id='c'*32,request_scope='tenant/order',amount=10)
        self.add(graph,1,operations=[operation])
        with self.assertRaisesRegex(GraphError,'620061'):
            self.add(graph,2,(1,),operations=[{**operation,'amount':20}])
        self.add(graph,3,(1,),operations=[{**operation,'request_scope':'other/order','amount':20}])

    def test_import_copies_mutable_payload(self):
        graph=Graph();document=node(1);graph.add(document,digest(document));document['actor']='mutated'
        self.assertNotIn('actor',graph.document(f'{1:032x}'))

    def test_independent_fields_combine_as_unvalidated_proposal(self):
        result=merge_row(dict(a=1,b=1),dict(a=2,b=1),dict(a=1,b=3))
        self.assertEqual(result['value'],dict(a=2,b=3));self.assertEqual(result['conflicts'],[])

    def test_equal_stock_values_are_not_equal_sales(self):
        result=merge_row(dict(stock=10),dict(stock=9),dict(stock=9))
        self.assertEqual(result['conflicts'][0]['code'],'semantic_same_value')
        retry=merge_row(dict(stock=10),dict(stock=9),dict(stock=9),target_operations=('verified-op',),source_operations=('verified-op',))
        self.assertTrue(retry['deduplicated'])

    def test_update_delete_and_key_lifecycle_conflicts(self):
        self.assertEqual(merge_row(dict(a=1),None,dict(a=2))['conflicts'][0]['code'],'row_lifecycle_conflict')
        self.assertTrue(merge_row(None,dict(a=1),dict(a=2))['conflicts'])
        self.assertEqual(merge_row(dict(a=1),dict(a=1),None)['value'],None)

    def test_different_field_values_conflict(self):
        result=merge_row(dict(a=1),dict(a=2),dict(a=3))
        self.assertEqual(result['conflicts'],[dict(field='a',code='field_conflict')])

    def test_nonfinite_or_invalid_unicode_is_rejected(self):
        with self.assertRaisesRegex(GraphError,'620060'):digest(dict(value=float('nan')))
        with self.assertRaisesRegex(GraphError,'620060'):digest(dict(value='\ud800'))

    def test_untrusted_shape_and_parent_types_are_bounded(self):
        document=node(1);document['parents']=[{}]
        with self.assertRaisesRegex(GraphError,'620060'):Graph().add(document,digest(document))
        document={};current=document
        for _ in range(70):current['x']={};current=current['x']
        with self.assertRaisesRegex(GraphError,'620065'):digest(document)
        with self.assertRaisesRegex(GraphError,'620060'):digest({1:'numeric key'})


if __name__=='__main__':unittest.main()
